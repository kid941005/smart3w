"""运行期可调参数：搜索/抓取默认值、超时与结果缓存策略。

配置仅保存用户在 WebUI 中覆盖的字段，值和范围在写入前严格校验；未覆盖字段
始终跟随启动环境变量与模块常量。运行时通过 getter 读取，保存后即时生效，
无需重启容器。配置与搜索 provider 共用 SMART3W_PROVIDER_CONFIG_FILE。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class RuntimeSettingSpec:
    key: str
    env: str | None
    default: int
    minimum: int
    maximum: int
    group: str
    label: str
    description: str
    unit: str
    fallback_key: str | None = None


RUNTIME_SPECS: tuple[RuntimeSettingSpec, ...] = (
    RuntimeSettingSpec(
        key="search_count",
        env=None,
        default=10,
        minimum=1,
        maximum=100,
        group="搜索",
        label="默认搜索结果数量",
        description="MCP 搜索未显式传 count 时使用；调用方显式参数仍优先。",
        unit="条",
    ),
    RuntimeSettingSpec(
        key="read_top",
        env=None,
        default=0,
        minimum=0,
        maximum=5,
        group="搜索",
        label="默认即读正文条数",
        description="搜索未显式传 read_top 时使用；0 表示不自动读取正文。",
        unit="条",
    ),
    RuntimeSettingSpec(
        key="read_top_timeout",
        env="SMART3W_READ_TOP_TIMEOUT",
        default=8,
        minimum=1,
        maximum=60,
        group="搜索",
        label="即读单页超时",
        description="搜索顺带读取每条结果正文时的单页抓取超时预算。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="search_cache_ttl",
        env="SMART3W_SEARCH_CACHE_TTL",
        default=300,
        minimum=0,
        maximum=604800,
        group="搜索与缓存",
        label="搜索缓存 TTL",
        description="普通搜索结果的缓存有效期；0 表示不缓存。未覆盖且未设置 SMART3W_SEARCH_CACHE_TTL 时跟随抓取缓存 TTL。",
        unit="秒",
        fallback_key="cache_ttl",
    ),
    RuntimeSettingSpec(
        key="search_recent_cache_ttl",
        env="SMART3W_SEARCH_RECENT_CACHE_TTL",
        default=60,
        minimum=0,
        maximum=604800,
        group="搜索与缓存",
        label="时效搜索缓存 TTL",
        description="time_range=day/week 等时效搜索的结果缓存有效期；0 表示不缓存。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="cache_ttl",
        env="SMART3W_CACHE_TTL",
        default=300,
        minimum=0,
        maximum=604800,
        group="搜索与缓存",
        label="抓取缓存 TTL",
        description="单页抓取 max_age_seconds=-1 时采用的缓存新鲜度；0 表示不缓存。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="cache_max_entries",
        env="SMART3W_CACHE_SIZE",
        default=64,
        minimum=1,
        maximum=4096,
        group="搜索与缓存",
        label="结果缓存最大条目数",
        description="抓取与搜索缓存共用的 LRU 容量上限；超过后淘汰最久未使用条目。",
        unit="条",
    ),
    RuntimeSettingSpec(
        key="fetch_timeout",
        env="SMART3W_TIMEOUT",
        default=30,
        minimum=1,
        maximum=120,
        group="抓取与超时",
        label="默认单请求超时",
        description="fetch/crawl/extract/interact 等 MCP 工具未显式传 timeout 时的默认值。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="max_fetch_seconds",
        env="SMART3W_MAX_FETCH_SECONDS",
        default=110,
        minimum=10,
        maximum=600,
        group="抓取与超时",
        label="单次抓取总时长上限",
        description="单次抓取（含 smart 降级链）子进程的整体墙钟上限。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="request_budget_seconds",
        env="SMART3W_REQUEST_BUDGET_SECONDS",
        default=110,
        minimum=10,
        maximum=600,
        group="抓取与超时",
        label="单次 MCP 请求总预算",
        description="单次 search/crawl/extract/interact 请求的总时长预算，应小于客户端调用超时。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="max_crawl_seconds",
        env="SMART3W_MAX_CRAWL_SECONDS",
        default=110,
        minimum=10,
        maximum=600,
        group="抓取与超时",
        label="递归抓取总时长上限",
        description="seed_url 递归爬取的整体墙钟预算，逐页抓取与排队共用。",
        unit="秒",
    ),
    RuntimeSettingSpec(
        key="crawl_max_depth",
        env=None,
        default=1,
        minimum=1,
        maximum=5,
        group="抓取与超时",
        label="默认递归抓取深度",
        description="递归抓取未显式传 max_depth 时使用；显式 max_depth=0 仍按 1 层处理。",
        unit="层",
    ),
    RuntimeSettingSpec(
        key="crawl_max_pages",
        env=None,
        default=20,
        minimum=1,
        maximum=500,
        group="抓取与超时",
        label="默认递归最多页面数",
        description="递归抓取未显式传 max_pages 时使用的页面数量上限。",
        unit="页",
    ),
    RuntimeSettingSpec(
        key="fusion_search_budget_seconds",
        env=None,
        default=30,
        minimum=2,
        maximum=120,
        group="搜索与缓存",
        label="多源融合搜索预算",
        description="WebUI 默认选择多源融合或显式 provider=multi/deep 时，并发查询多个搜索来源共享的总等待预算；超过预算后使用已返回的结果。",
        unit="秒",
    ),
)

RUNTIME_SPECS_BY_KEY: dict[str, RuntimeSettingSpec] = {spec.key: spec for spec in RUNTIME_SPECS}
RUNTIME_KEYS: tuple[str, ...] = tuple(spec.key for spec in RUNTIME_SPECS)
RUNTIME_DEFAULTS: dict[str, int] = {spec.key: spec.default for spec in RUNTIME_SPECS}

_RESET_HOOKS_LOCK = threading.RLock()
_RESET_HOOKS: list[tuple[Callable[..., None], frozenset[str] | None]] = []


class RuntimeSettingsError(ValueError):
    """运行期设置无效；错误信息不包含敏感数据。"""


def _env_int(name: str | None) -> int | None:
    if not name:
        return None
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _clamp(value: int, spec: RuntimeSettingSpec) -> int:
    return max(spec.minimum, min(spec.maximum, value))


def env_default_for(spec: RuntimeSettingSpec) -> int:
    """解析环境变量提供的默认值；未设置或非法时回退规格默认值。"""
    raw = _env_int(spec.env)
    if raw is not None:
        return _clamp(raw, spec)
    if spec.fallback_key:
        other = RUNTIME_SPECS_BY_KEY[spec.fallback_key]
        raw = _env_int(other.env)
        if raw is not None:
            return _clamp(raw, spec)
    return spec.default


def _validate_value(spec: RuntimeSettingSpec, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeSettingsError(f"{spec.label}必须是整数")
    if value < spec.minimum or value > spec.maximum:
        raise RuntimeSettingsError(
            f"{spec.label}必须在 {spec.minimum}-{spec.maximum} 之间"
        )
    return value


def normalize_runtime_settings(value: object) -> dict[str, int]:
    """校验配置文件中保存的覆盖值；仅允许已知字段及范围内的整数。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RuntimeSettingsError("运行期设置必须是对象")
    normalized: dict[str, int] = {}
    for raw_key, raw_value in value.items():
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        spec = RUNTIME_SPECS_BY_KEY.get(key)
        if spec is None:
            raise RuntimeSettingsError("存在未知的运行期设置项")
        normalized[key] = _validate_value(spec, raw_value)
    return normalized


def _saved_overrides() -> dict[str, int]:
    # 延迟导入避免 provider_config（导入本模块做校验）与 runtime getter 循环。
    from smart3w_provider_config import load_provider_config

    config = load_provider_config(strict=False)
    raw = config.get("runtime")
    if not isinstance(raw, dict):
        return {}
    saved: dict[str, int] = {}
    for key, value in raw.items():
        spec = RUNTIME_SPECS_BY_KEY.get(key)
        if spec is not None and isinstance(value, int) and not isinstance(value, bool):
            saved[key] = value
    return saved


def get_runtime_setting(key: str, fallback: int) -> int:
    """运行时读取：WebUI 保存的覆盖值优先，否则返回夹取到规格范围的模块常量。

    fallback 让现有环境变量、mcp_server 常量与测试 monkeypatch 继续生效。
    整数 fallback 按 RUNTIME_SPECS 边界夹取，避免环境变量越界后与 UI/校验器
    不一致；测试使用的浮点小常量保持原值，便于加速超时测试。
    """
    saved = _saved_overrides()
    if key in saved:
        return saved[key]
    spec = RUNTIME_SPECS_BY_KEY.get(key)
    if spec is not None and spec.fallback_key in saved:
        # 搜索缓存 TTL 未单独覆盖/设置 env 时，继承运行时抓取缓存 TTL 覆盖值。
        if spec.env and _env_int(spec.env) is None and spec.fallback_key is not None:
            return saved[spec.fallback_key]
    if spec is not None and isinstance(fallback, int) and not isinstance(fallback, bool):
        return _clamp(fallback, spec)
    return fallback


def effective_runtime_settings() -> dict[str, int]:
    """返回完整生效值：覆盖值 > 环境变量默认 > 规格默认。"""
    saved = _saved_overrides()
    result: dict[str, int] = {}
    for spec in RUNTIME_SPECS:
        if spec.key in saved:
            result[spec.key] = saved[spec.key]
        elif (
            spec.env is not None
            and _env_int(spec.env) is None
            and spec.fallback_key is not None
            and spec.fallback_key in saved
        ):
            result[spec.key] = saved[spec.fallback_key]
        else:
            result[spec.key] = env_default_for(spec)
    return result


def runtime_settings_digest(keys: Iterable[str] | str | None = None) -> str:
    """返回选定生效运行期设置的稳定 SHA-256 摘要，供结果缓存键隔离语义变化。"""
    effective = effective_runtime_settings()
    if keys is None:
        selected = effective
    else:
        if isinstance(keys, str):
            raw_keys: list[str] = [keys]
        else:
            try:
                raw_keys = list(keys)
            except TypeError as exc:
                raise RuntimeSettingsError("运行期设置摘要 keys 必须是字符串序列") from exc
        selected = {}
        for key in raw_keys:
            if not isinstance(key, str) or key not in effective:
                raise RuntimeSettingsError("运行期设置摘要包含未知设置项")
            selected[key] = effective[key]
    encoded = json.dumps(selected, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def runtime_settings_state() -> dict[str, Any]:
    """WebUI 状态：每个字段的生效值、保存值、环境/默认来源与范围。"""
    saved = _saved_overrides()
    effective = effective_runtime_settings()
    fields: list[dict[str, Any]] = []
    for spec in RUNTIME_SPECS:
        override = saved.get(spec.key)
        if override is not None:
            source = "webui"
        elif spec.env and _env_int(spec.env) is not None:
            source = "env"
        elif (
            spec.env is not None
            and _env_int(spec.env) is None
            and spec.fallback_key is not None
            and spec.fallback_key in saved
        ):
            source = "webui"
        elif spec.fallback_key and _env_int(RUNTIME_SPECS_BY_KEY[spec.fallback_key].env) is not None:
            source = "env"
        else:
            source = "default"
        fields.append(
            {
                "key": spec.key,
                "value": effective[spec.key],
                "override": override,
                "default": env_default_for(spec),
                "factory_default": spec.default,
                "env": spec.env,
                "min": spec.minimum,
                "max": spec.maximum,
                "group": spec.group,
                "label": spec.label,
                "description": spec.description,
                "unit": spec.unit,
                "source": source,
            }
        )
    return {"fields": fields}


def register_reset_hook(
    hook: Callable[..., None], keys: Iterable[str] | str | None = None
) -> None:
    """注册保存后的回调（同一回调只注册一次）。

    ``keys=None`` 保留旧语义：保存任意设置都无参调用；传入设置名集合时仅在这些
    设置的**生效值**发生变化时调用，并把变更集合传给回调。
    """
    if not callable(hook):
        raise TypeError("reset hook 必须可调用")
    scope: frozenset[str] | None
    if keys is None:
        scope = None
    else:
        if isinstance(keys, str):
            raw_keys: list[str] = [keys]
        else:
            try:
                raw_keys = list(keys)
            except TypeError as exc:
                raise TypeError("reset hook 的 keys 必须是字符串集合") from exc
        normalized: set[str] = set()
        for key in raw_keys:
            if not isinstance(key, str) or key not in RUNTIME_SPECS_BY_KEY:
                raise RuntimeSettingsError("reset hook 的 keys 包含未知运行期设置项")
            normalized.add(key)
        scope = frozenset(normalized)
    with _RESET_HOOKS_LOCK:
        if not any(existing is hook or existing == hook for existing, _scope in _RESET_HOOKS):
            _RESET_HOOKS.append((hook, scope))


def _run_reset_hooks(changed: frozenset[str] | None = None) -> None:
    with _RESET_HOOKS_LOCK:
        hooks = list(_RESET_HOOKS)
    for hook, scope in hooks:
        try:
            if scope is None:
                hook()
            elif changed is None or (scope & changed):
                hook(frozenset(RUNTIME_KEYS) if changed is None else changed)
        except Exception:  # noqa: BLE001 - 清理失败不回滚已保存配置
            pass


def set_runtime_settings(updates: object) -> dict[str, Any]:
    """合并保存运行期覆盖；None 表示清除该字段覆盖并回退环境/默认值。"""
    if not isinstance(updates, dict):
        raise RuntimeSettingsError("运行期设置必须是对象")
    cleaned: dict[str, int | None] = {}
    for raw_key, raw_value in updates.items():
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        spec = RUNTIME_SPECS_BY_KEY.get(key)
        if spec is None:
            raise RuntimeSettingsError("存在未知的运行期设置项")
        if raw_value is None:
            cleaned[key] = None
        else:
            cleaned[key] = _validate_value(spec, raw_value)

    # 延迟导入：provider_config 顶层导入 normalize，不应形成循环。
    from smart3w_provider_config import _mutate

    def mutate(config: dict[str, Any]) -> None:
        runtime = dict(config.get("runtime") or {})
        for key, value in cleaned.items():
            if value is None:
                runtime.pop(key, None)
            else:
                runtime[key] = value
        config["runtime"] = runtime

    before = effective_runtime_settings()
    saved = _mutate(mutate)
    after = effective_runtime_settings()
    changed = frozenset(key for key in RUNTIME_KEYS if before.get(key) != after.get(key))
    _run_reset_hooks(changed)
    return saved
