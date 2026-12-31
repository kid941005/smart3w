"""搜索 provider 的运行时配置：顺序、免费清单、停用状态、默认策略与 WebUI 密钥。

WebUI 写入的配置保存在 SMART3W_PROVIDER_CONFIG_FILE；未显式设置时与 SMART3W_JOB_STATE 同目录，
再否则位于 SMART3W_HOME 或 ~/.smart3w/provider_config.json。
密钥只在本机文件与请求内存中出现，不会出现在日志、诊断或 WebUI 响应中。
环境变量中的密钥仍然生效且只读；WebUI 保存的密钥按 provider 追加在后并自动去重。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from smart3w_fetch_cache import fsync_parent_dir
from smart3w_provider_health import key_fingerprint
from smart3w_provider_meta import EXTERNAL_PROVIDER_ORDER, PROVIDER_NAMES, SEARXNG
from smart3w_runtime_settings import RuntimeSettingsError, normalize_runtime_settings

DEFAULT_FREE_PROVIDERS = (SEARXNG,)
# Omitted provider now means balanced multi-source fusion (up to three healthy
# sources).  Explicit providers, priority/free/auto remain unchanged.
DEFAULT_SEARCH_PROVIDER = "multi"
DEFAULT_SEARXNG_INSTANCE = "https://searxng.example.com:59826"
MAX_SEARXNG_INSTANCE_CHARS = 2048
CONFIG_VERSION = 1
MAX_CONFIG_FILE_BYTES = 1024 * 1024
MAX_API_KEY_CHARS = 8192
DEFAULT_PROVIDER_MODES = ("free", "priority", "auto", "multi", "deep")
PROVIDER_ALIASES = {
    "searx": "searxng",
    "brave-search": "brave",
    "deepseek-search": "deepseek",
    "exa-search": "exa",
    "firecrawl-search": "firecrawl",
    "yuanbao-search": "yuanbao",
    "tencent-yuanbao": "yuanbao",
    "doubao-search": "doubao",
    "volcengine": "doubao",
    "volcengine-search": "doubao",
    "volcengine-doubao": "doubao",
    "any-search": "anysearch",
    "any_search": "anysearch",
}

_DEFAULT_PROVIDER_ERROR = f"default_provider 必须是 {'/'.join(DEFAULT_PROVIDER_MODES)} 或已知 provider"

_CONFIG_LOCK = threading.RLock()


class ProviderConfigError(RuntimeError):
    """配置无效或不可读写；错误信息不包含密钥明文。"""


class ProviderKeyNotFound(ProviderConfigError):
    """要移除的 WebUI 密钥不存在。"""


class ProviderKeyDuplicate(ProviderConfigError):
    """要求拒绝重复时，密钥已保存在配置中。"""


def canonical_provider(value: object) -> str:
    if not isinstance(value, str):
        return ""
    name = value.strip().lower()
    return PROVIDER_ALIASES.get(name, name)


def canonical_provider_chain(value: object) -> str:
    """规范化逗号分隔的 provider/fallback 链；保留顺序、去空项，不丢弃未知 token。"""
    if not isinstance(value, str):
        return ""
    parts = [canonical_provider(part) for part in value.split(",")]
    return ",".join(part for part in parts if part)


def provider_config_path() -> Path:
    """配置文件位置：显式环境变量 → 与 SMART3W_JOB_STATE 同目录 → ~/.smart3w。"""
    explicit = (os.environ.get("SMART3W_PROVIDER_CONFIG_FILE") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    job_state = (os.environ.get("SMART3W_JOB_STATE") or "").strip()
    if job_state:
        return Path(job_state).expanduser().parent / "provider_config.json"
    home = (os.environ.get("SMART3W_HOME") or "").strip()
    base = Path(home).expanduser() if home else Path.home() / ".smart3w"
    return base / "provider_config.json"


def _empty_config() -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "order": None,
        "free_order": None,
        "disabled": [],
        "default_provider": None,
        "keys": {},
        "searxng_instance": None,
        "runtime": {},
    }


def validate_api_key(value: object) -> str:
    if not isinstance(value, str):
        raise ProviderConfigError("API Key 必须是字符串")
    key = value.strip()
    if not key:
        raise ProviderConfigError("API Key 不能为空")
    if len(key) > MAX_API_KEY_CHARS:
        raise ProviderConfigError("API Key 过长")
    if any(ord(ch) < 33 or ord(ch) == 127 or ch.isspace() for ch in key):
        raise ProviderConfigError("API Key 不能包含空白或控制字符")
    return key


def validate_searxng_instance(value: object) -> str:
    """校验 SearXNG 基地址；不把可能含凭据的原始串写入错误信息。"""
    if not isinstance(value, str):
        raise ProviderConfigError("SearXNG 实例地址必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ProviderConfigError("SearXNG 实例地址不能为空")
    if len(cleaned) > MAX_SEARXNG_INSTANCE_CHARS:
        raise ProviderConfigError("SearXNG 实例地址过长")
    if "\\" in cleaned or any(ord(ch) <= 32 or ord(ch) == 127 for ch in cleaned):
        raise ProviderConfigError("SearXNG 实例地址不能包含空白、控制字符或反斜杠")
    try:
        parsed = urlsplit(cleaned)
        parsed.port
    except ValueError:
        raise ProviderConfigError("SearXNG 实例地址格式无效（请检查端口或 IPv6 地址）") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ProviderConfigError("SearXNG 实例地址必须是完整的 http:// 或 https:// 地址")
    if parsed.username is not None or parsed.password is not None:
        raise ProviderConfigError("SearXNG 实例地址不能包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ProviderConfigError("SearXNG 实例地址不能包含查询参数或 # 片段")
    return cleaned.rstrip("/")


def _normalize_name_list(value: object, field: str, *, allowed: tuple[str, ...]) -> list[str]:
    if not isinstance(value, list):
        raise ProviderConfigError(f"{field} 必须是字符串列表")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ProviderConfigError(f"{field} 必须是字符串列表")
        name = canonical_provider(item)
        if not name or name not in allowed:
            continue
        if name not in names:
            names.append(name)
    return names


def _validate_config(data: object) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProviderConfigError("provider 配置根节点必须是 JSON 对象")
    version = data.get("version", CONFIG_VERSION)
    if isinstance(version, bool) or version != CONFIG_VERSION:
        raise ProviderConfigError("不支持的 provider 配置版本")

    raw_order = data.get("order")
    if raw_order is None:
        order = None
    else:
        order = _normalize_name_list(raw_order, "order", allowed=PROVIDER_NAMES)
        for name in PROVIDER_NAMES:
            if name not in order:
                order.append(name)

    raw_free = data.get("free_order")
    free_order = None if raw_free is None else _normalize_name_list(raw_free, "free_order", allowed=PROVIDER_NAMES)

    raw_disabled = data.get("disabled", [])
    disabled = _normalize_name_list(raw_disabled, "disabled", allowed=PROVIDER_NAMES)

    raw_default = data.get("default_provider")
    if raw_default is None or raw_default == "":
        default_provider = None
    elif not isinstance(raw_default, str):
        raise ProviderConfigError("default_provider 必须是字符串或 null")
    else:
        name = canonical_provider(raw_default)
        if name == "env":
            default_provider = None
        elif name in DEFAULT_PROVIDER_MODES or name in PROVIDER_NAMES:
            default_provider = name
        else:
            raise ProviderConfigError(_DEFAULT_PROVIDER_ERROR)

    raw_keys = data.get("keys", {})
    if raw_keys is None:
        raw_keys = {}
    if not isinstance(raw_keys, dict):
        raise ProviderConfigError("keys 必须是 provider 到字符串列表的对象")
    keys: dict[str, list[str]] = {}
    for raw_name, raw_values in raw_keys.items():
        name = canonical_provider(raw_name)
        if name not in EXTERNAL_PROVIDER_ORDER:
            continue
        if not isinstance(raw_values, list):
            raise ProviderConfigError(f"{name} 的 keys 必须是字符串列表")
        cleaned: list[str] = []
        for raw_value in raw_values:
            key = validate_api_key(raw_value)
            if key not in cleaned:
                cleaned.append(key)
        if cleaned:
            keys[name] = cleaned

    raw_instance = data.get("searxng_instance")
    if raw_instance is None or (isinstance(raw_instance, str) and not raw_instance.strip()):
        searxng_instance = None
    else:
        searxng_instance = validate_searxng_instance(raw_instance)

    try:
        runtime = normalize_runtime_settings(data.get("runtime", {}))
    except RuntimeSettingsError as exc:
        raise ProviderConfigError(str(exc)) from None

    return {
        "version": CONFIG_VERSION,
        "order": order,
        "free_order": free_order,
        "disabled": disabled,
        "default_provider": default_provider,
        "keys": keys,
        "searxng_instance": searxng_instance,
        "runtime": runtime,
    }


def _degraded_config(error: ProviderConfigError) -> dict[str, Any]:
    """返回显式降级配置：保留空配置结构，同时标记 degraded 与脱敏错误原因。"""
    config = _empty_config()
    config["degraded"] = True
    config["config_error"] = str(error) or "provider 配置无效"
    return config


def load_provider_config(*, strict: bool = True) -> dict[str, Any]:
    """读取并规范化配置。

    strict=True（默认）遇到损坏、超限或不可读文件时抛出 ProviderConfigError。
    strict=False 供运行时显式降级：返回空配置，但附带 ``degraded=True`` 与
    脱敏的 ``config_error``，调用方必须把它作为降级信号对外暴露，不能当作
    用户未保存配置；环境变量中的密钥仍可用。
    """
    try:
        path = provider_config_path()
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return _empty_config()
        except OSError as exc:
            raise ProviderConfigError(f"无法读取 provider 配置文件: {exc}") from exc
        if len(raw) > MAX_CONFIG_FILE_BYTES:
            raise ProviderConfigError("provider 配置文件超过大小上限")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ProviderConfigError("provider 配置文件不是合法 JSON") from exc
        return _validate_config(data)
    except ProviderConfigError as exc:
        if strict:
            raise
        return _degraded_config(exc)


def save_provider_config(config: dict[str, Any]) -> dict[str, Any]:
    validated = _validate_config(config)
    path = provider_config_path()
    temp_path = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(validated, ensure_ascii=False, indent=2) + "\n"
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = handle.name
            if os.name != "nt":
                os.chmod(temp_path, 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = ""
        fsync_parent_dir(path.parent)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError as exc:
        raise ProviderConfigError(f"无法保存 provider 配置文件: {exc}") from exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    return validated


def _mutate(mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    with _CONFIG_LOCK:
        config = load_provider_config(strict=True)
        updated = copy.deepcopy(config)
        mutator(updated)
        return save_provider_config(updated)


def _require_provider(name: object, *, external: bool = False) -> str:
    canonical = canonical_provider(name)
    allowed = EXTERNAL_PROVIDER_ORDER if external else PROVIDER_NAMES
    if canonical not in allowed:
        raise ProviderConfigError("未知的 provider")
    return canonical


def set_provider_order(order: list[str]) -> dict[str, Any]:
    if not isinstance(order, list):
        raise ProviderConfigError("order 必须是列表")
    names: list[str] = []
    for item in order:
        if not isinstance(item, str):
            raise ProviderConfigError("order 只能包含 provider 名称")
        name = canonical_provider(item)
        if name not in PROVIDER_NAMES:
            raise ProviderConfigError("order 包含未知的 provider")
        if name in names:
            raise ProviderConfigError("order 不能包含重复的 provider")
        names.append(name)
    if len(names) != len(PROVIDER_NAMES):
        raise ProviderConfigError("order 必须包含全部 provider")

    def mutate(config: dict[str, Any]) -> None:
        config["order"] = names

    return _mutate(mutate)


def set_free_providers(names: list[str]) -> dict[str, Any]:
    if not isinstance(names, list):
        raise ProviderConfigError("free_order 必须是列表")
    cleaned: list[str] = []
    for item in names:
        if not isinstance(item, str):
            raise ProviderConfigError("free_order 只能包含 provider 名称")
        name = canonical_provider(item)
        if name not in PROVIDER_NAMES:
            raise ProviderConfigError("free_order 包含未知的 provider")
        if name not in cleaned:
            cleaned.append(name)

    def mutate(config: dict[str, Any]) -> None:
        config["free_order"] = cleaned

    return _mutate(mutate)


def set_provider_enabled(name: object, enabled: bool) -> dict[str, Any]:
    canonical = _require_provider(name)
    if not isinstance(enabled, bool):
        raise ProviderConfigError("enabled 必须是布尔值")

    def mutate(config: dict[str, Any]) -> None:
        disabled = [item for item in config["disabled"] if item != canonical]
        if not enabled:
            disabled.append(canonical)
        config["disabled"] = disabled

    return _mutate(mutate)


def set_default_provider(value: object) -> dict[str, Any]:
    if value is None or value == "" or value == "env":
        normalized = None
    elif not isinstance(value, str):
        raise ProviderConfigError("default_provider 必须是字符串或 null")
    else:
        name = canonical_provider(value)
        if name == "env":
            normalized = None
        elif name in DEFAULT_PROVIDER_MODES or name in PROVIDER_NAMES:
            normalized = name
        else:
            raise ProviderConfigError(_DEFAULT_PROVIDER_ERROR)

    def mutate(config: dict[str, Any]) -> None:
        config["default_provider"] = normalized

    return _mutate(mutate)


def set_searxng_instance(value: object) -> dict[str, Any]:
    """保存 SearXNG 主实例地址；None 或空字符串清除覆盖，重新跟随环境变量。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        normalized = None
    else:
        normalized = validate_searxng_instance(value)

    def mutate(config: dict[str, Any]) -> None:
        config["searxng_instance"] = normalized

    return _mutate(mutate)


def effective_searxng_instance(explicit: str = "") -> str:
    """生效的 SearXNG 主实例：调用方显式值 → WebUI 保存值 → 环境变量 → 默认实例。"""
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    saved = load_provider_config(strict=False).get("searxng_instance")
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    env_value = (os.environ.get("SEARXNG_INSTANCE") or "").strip()
    return env_value or DEFAULT_SEARXNG_INSTANCE


def add_provider_key(
    name: object,
    key: object,
    *,
    reject_duplicate: bool = False,
) -> dict[str, Any]:
    canonical = _require_provider(name, external=True)
    cleaned = validate_api_key(key)

    def mutate(config: dict[str, Any]) -> None:
        keys = config["keys"].setdefault(canonical, [])
        if cleaned in keys:
            if reject_duplicate:
                raise ProviderKeyDuplicate("该 API Key 已存在（环境变量或 WebUI 配置），无需重复添加")
            return
        keys.append(cleaned)

    return _mutate(mutate)


def remove_provider_key(name: object, fingerprint: str) -> dict[str, Any]:
    canonical = _require_provider(name, external=True)
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise ProviderConfigError("缺少密钥指纹")
    target = fingerprint.strip()

    def mutate(config: dict[str, Any]) -> None:
        stored = config["keys"].get(canonical, [])
        remaining = [key for key in stored if key_fingerprint(canonical, key) != target]
        if len(remaining) == len(stored):
            raise ProviderKeyNotFound("要移除的密钥不存在")
        if remaining:
            config["keys"][canonical] = remaining
        else:
            config["keys"].pop(canonical, None)

    return _mutate(mutate)


def effective_priority_order(config: dict[str, Any] | None = None) -> list[str]:
    source = config if config is not None else load_provider_config(strict=False)
    order = source.get("order")
    if isinstance(order, list):
        names = [name for name in order if name in PROVIDER_NAMES]
        for name in PROVIDER_NAMES:
            if name not in names:
                names.append(name)
        return names
    return list(PROVIDER_NAMES)


def resolve_requested_provider(provider: str = "") -> str:
    """显式 provider 优先；否则 WebUI 默认策略覆盖环境变量，最后回退 multi。

    WebUI 默认策略中的 multi/deep 分别启用均衡（最多 3 个来源）与深度
    （最多 6 个来源）并发融合；其余模式仍只采用首个可用来源的结果。
    """
    explicit = provider.strip().lower() if isinstance(provider, str) else ""
    if explicit:
        return explicit
    override = load_provider_config(strict=False).get("default_provider")
    if isinstance(override, str) and override.strip():
        return override.strip().lower()
    return canonical_provider(os.environ.get("SMART3W_SEARCH_PROVIDER") or DEFAULT_SEARCH_PROVIDER)


def search_routing_signature(provider: str = "") -> str:
    """返回搜索路由配置摘要，供 MCP 结果缓存隔离不同生效策略。

    provider 留空时包含 WebUI 默认策略或环境变量默认值；同时覆盖卡片顺序、
    免费清单、启停、密钥增删以及 fallback/免费清单的环境变量。
    仅返回 SHA-256 摘要，不暴露配置或密钥；损坏配置沿用运行时的空配置降级。
    """
    config = load_provider_config(strict=False)
    # runtime 设置由搜索缓存键的 runtime_settings_digest 单独隔离；此处只保留路由配置，
    # 避免保存与搜索路由无关的运行期设置时误使所有路由摘要失效。
    routing_config = {key: value for key, value in config.items() if key != "runtime"}
    explicit = canonical_provider(provider) if isinstance(provider, str) else ""
    if explicit:
        requested = explicit
    else:
        override = config.get("default_provider")
        if isinstance(override, str) and override.strip():
            requested = canonical_provider(override)
        else:
            requested = canonical_provider(os.environ.get("SMART3W_SEARCH_PROVIDER") or DEFAULT_SEARCH_PROVIDER)
            if not requested:
                requested = DEFAULT_SEARCH_PROVIDER
    payload = {
        "requested": requested,
        "config": routing_config,
        "searxng_instance": effective_searxng_instance(),
        "env_free": canonical_provider_chain(os.environ.get("SMART3W_SEARCH_FREE_PROVIDERS") or ""),
        "env_fallback": canonical_provider_chain(os.environ.get("SMART3W_SEARCH_FALLBACKS") or ""),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
