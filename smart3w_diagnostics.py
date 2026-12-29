"""脱敏诊断导出（纯本地事实，不发起网络搜索/抓取）。

公开 API:
- ``build_diagnostics_text(doctor_result=None, *, check_search=None, search_health=None,
  environ=None) -> str``：把 doctor 已收集的事实（providers/cache/search/rust）渲染为脱敏文本；
  doctor_result 缺失的部分（config/paths/quota 等）本地补采。
- ``export_diagnostics(*, check_search=False, search_health=None, facts=None,
  environ=None) -> str``：独立采集 + 渲染脱敏文本。
- ``collect_diagnostics(*, check_search=False, search_health=None, facts=None,
  environ=None, secrets=None) -> dict``：返回结构化诊断事实（未渲染）。
- ``render_diagnostics_text(diagnostics, *, secrets=None, environ=None) -> str``：渲染并脱敏。
- ``collect_secret_values(environ=None) -> list[str]``：收集需要精确替换的 secret 值。
- ``redact_path(path, *, environ=None) -> str``：路径脱敏（home -> ``~``，数据目录 -> ``<data>``，
  配置文件 -> ``<config>``，不暴露用户名）。

脱敏策略：渲染出的整段文本最终统一经过 ``smart3w_redact.redact_path/redact_secrets``；
环境变量名含 KEY/TOKEN/SECRET/PASSW/PWD/CREDENTIAL/AUTH/BEARER 的值（长度 >= 8）以及
provider 配置中的 key 值会作为精确 secret 追加替换。本模块不输出任何 key/token/secret 值、
不输出完整环境变量或原始配置内容；子观测失败只记录错误类型名。
"""

from __future__ import annotations

import json
import os
import platform
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from smart3w_redact import environment_secrets, redact_secrets, sanitize_error
from smart3w_version import __version__

_BROAD_SECRET_NAME_RE = re.compile(r"(?i)(?:KEY|TOKEN|SECRET|PASSW|PWD|CREDENTIAL|AUTH|BEARER)")
_MIN_EXTRA_ENV_SECRET_LENGTH = 8
_MIN_CONFIG_SECRET_LENGTH = 4
_WHITESPACE_RE = re.compile(r"\s+")

__all__ = [
    "build_diagnostics_text",
    "collect_diagnostics",
    "collect_secret_values",
    "export_diagnostics",
    "redact_path",
    "render_diagnostics_text",
]


def _env_source(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _home_dir(environ: Mapping[str, str] | None = None) -> str:
    env = _env_source(environ)
    for key in ("USERPROFILE", "HOME"):
        value = env.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    try:
        return str(Path.home())
    except Exception:
        return ""


def _path_variants(path_text: str) -> list[str]:
    text = path_text.strip().rstrip("\\/")
    if not text:
        return []
    variants = {text, text.replace("\\", "/"), text.replace("/", "\\")}
    return sorted((item for item in variants if item), key=len, reverse=True)


def _replace_prefix(text: str, prefix: str, token: str) -> str:
    if not prefix:
        return text
    for variant in _path_variants(prefix):
        pattern = re.compile(re.escape(variant) + r"(?=$|[\\/])", re.IGNORECASE)
        text = pattern.sub(token, text)
    return text


def redact_path(path: object, *, environ: Mapping[str, str] | None = None) -> str:
    """路径脱敏：配置文件 -> ``<config>``，数据目录 -> ``<data>``，home -> ``~``，不暴露用户名。"""
    text = "" if path is None else str(path)
    if not text:
        return ""
    env = _env_source(environ)
    home = _home_dir(environ)
    data_dir = (env.get("SMART3W_HOME") or "").strip()
    if not data_dir and home:
        data_dir = str(Path(home) / ".smart3w")
    try:
        from smart3w_provider_config import provider_config_path

        config_file = str(provider_config_path())
    except Exception:
        config_file = ""
    if config_file:
        lowered = text.lower()
        for variant in _path_variants(config_file):
            variant_lower = variant.lower()
            if lowered == variant_lower:
                text = "<config>"
                break
            if lowered.startswith(variant_lower + "\\") or lowered.startswith(variant_lower + "/"):
                text = "<config>" + text[len(variant) :]
                break
    if data_dir:
        text = _replace_prefix(text, data_dir, "<data>")
    if home:
        text = _replace_prefix(text, home, "~")
    text = re.sub(r"(?i)([A-Za-z]:[\\/]+Users[\\/]+)[^\\/]+", r"\1<user>", text)
    text = re.sub(r"(?i)(/home/|/Users/)[^/]+", r"\1<user>", text)
    return text


def collect_secret_values(environ: Mapping[str, str] | None = None) -> list[str]:
    """收集需要精确替换的 secret 值（仅内部使用，绝不输出）。"""
    env = _env_source(environ)
    found: set[str] = set()
    for value in environment_secrets(env):
        candidate = value.strip()
        if len(candidate) >= _MIN_EXTRA_ENV_SECRET_LENGTH:
            found.add(candidate)
    for name, value in env.items():
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        if not _BROAD_SECRET_NAME_RE.search(name):
            continue
        whole = value.strip()
        if len(whole) >= _MIN_EXTRA_ENV_SECRET_LENGTH:
            found.add(whole)
        for part in whole.split(","):
            token = part.strip()
            if len(token) >= _MIN_EXTRA_ENV_SECRET_LENGTH:
                found.add(token)
    return sorted(found, key=len, reverse=True)


def _config_secret_values(config: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(config, Mapping):
        return []
    keys = config.get("keys")
    found: set[str] = set()
    if isinstance(keys, Mapping):
        for raw in keys.values():
            items = raw if isinstance(raw, (list, tuple)) else [raw]
            for item in items:
                if isinstance(item, str):
                    candidate = item.strip()
                    if len(candidate) >= _MIN_CONFIG_SECRET_LENGTH:
                        found.add(candidate)
    return sorted(found, key=len, reverse=True)


def _fmt(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        text = _WHITESPACE_RE.sub(" ", value).strip()
        return text or '""'
    if isinstance(value, (Mapping, list, tuple)):
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            text = str(value)
        return _WHITESPACE_RE.sub(" ", text).strip()
    return _WHITESPACE_RE.sub(" ", str(value)).strip()


def _tri(value: object) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "unknown"


def _int_or_zero(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _str_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value if isinstance(item, (str, int, float)) and not isinstance(item, bool)]


def _collect_config() -> tuple[dict[str, Any], dict[str, Any] | None]:
    section: dict[str, Any] = {
        "path": "",
        "present": None,
        "version": None,
        "readable": None,
        "errorType": None,
        "defaultProvider": None,
        "order": None,
        "freeOrder": None,
        "disabled": [],
        "searxngInstance": None,
    }
    raw: Mapping[str, Any] | None = None
    try:
        from smart3w_provider_config import load_provider_config, provider_config_path

        path = provider_config_path()
        section["path"] = str(path)
    except Exception as exc:
        section["errorType"] = type(exc).__name__
        return section, None
    try:
        present = path.exists()
    except Exception as exc:
        section["errorType"] = type(exc).__name__
        present = None
    section["present"] = present
    try:
        if present:
            try:
                raw = load_provider_config(strict=True)
                section["readable"] = True
            except Exception as exc:
                section["errorType"] = type(exc).__name__
                section["readable"] = False
                try:
                    raw = load_provider_config(strict=False)
                except Exception:
                    raw = None
        else:
            raw = load_provider_config(strict=False)
            section["readable"] = True
    except Exception as exc:
        section["errorType"] = type(exc).__name__
        raw = None
    if isinstance(raw, Mapping) and section["readable"] is True:
        version = raw.get("version")
        if isinstance(version, (int, str)) and not isinstance(version, bool):
            section["version"] = version
        default_provider = raw.get("default_provider")
        section["defaultProvider"] = default_provider if isinstance(default_provider, str) else None
        order = raw.get("order")
        section["order"] = _str_list(order) if isinstance(order, (list, tuple)) else None
        free_order = raw.get("free_order")
        section["freeOrder"] = _str_list(free_order) if isinstance(free_order, (list, tuple)) else None
        disabled = raw.get("disabled")
        section["disabled"] = _str_list(disabled) if isinstance(disabled, (list, tuple)) else []
        instance = raw.get("searxng_instance")
        section["searxngInstance"] = instance if isinstance(instance, str) and instance else None
    return section, dict(raw) if isinstance(raw, Mapping) else None


def _collect_paths(environ: Mapping[str, str] | None) -> dict[str, str]:
    env = _env_source(environ)
    home = _home_dir(environ)
    data_dir = (env.get("SMART3W_HOME") or "").strip()
    if not data_dir and home:
        data_dir = str(Path(home) / ".smart3w")
    job_state = (env.get("SMART3W_JOB_STATE") or "").strip()
    if not job_state and data_dir:
        job_state = str(Path(data_dir) / "jobs.json")
    try:
        from smart3w_provider_config import provider_config_path

        config_file = str(provider_config_path())
    except Exception:
        config_file = ""
    try:
        from smart3w_quota_ledger import quota_ledger_path

        ledger = str(quota_ledger_path())
    except Exception:
        ledger = ""
    health = (env.get("SMART3W_PROVIDER_HEALTH_FILE") or "").strip() or "in-memory"
    return {
        "home": home or "unknown",
        "data": data_dir or "unknown",
        "configFile": config_file or "unknown",
        "jobState": job_state or "unknown",
        "quotaLedger": ledger or "unknown",
        "providerHealth": health,
    }


def _collect_providers() -> object:
    try:
        from smart3w_mcp_tools._server import srv

        return srv.provider_health_status()
    except Exception as exc:
        return {"error": type(exc).__name__}


def _collect_cache() -> object:
    try:
        from smart3w_cache_metrics import snapshot as cache_metrics_snapshot
        from smart3w_mcp_tools._server import srv

        store = srv.PersistentFetchCache.from_env(
            max_entries=int(srv.get_runtime_setting("cache_max_entries", srv.DEFAULT_CACHE_SIZE))
        )
        return cache_metrics_snapshot(store)
    except Exception as exc:
        return {"error": type(exc).__name__}


def _collect_quota() -> object:
    try:
        from smart3w_quota_ledger import local_quota_state

        state = local_quota_state()
    except Exception as exc:
        return {"error": type(exc).__name__}
    if isinstance(state, Mapping):
        return dict(state)
    return {"error": "TypeError"}


def _collect_rust() -> object:
    try:
        import smart3w_rust

        return smart3w_rust.doctor()
    except Exception as exc:
        return {"available": False, "errorType": type(exc).__name__}


def _collect_search() -> object:
    try:
        from smart3w_mcp_tools.doctor import _check_search_health

        return _check_search_health()
    except Exception as exc:
        return {"status": "error", "success": False, "errorType": type(exc).__name__}


def _normalize_providers(providers: object, config_section: Mapping[str, Any]) -> object:
    if isinstance(providers, Mapping):
        err = providers.get("error")
        return {"errorType": _fmt(err) if err is not None else "unexpected_payload"}
    if not isinstance(providers, (list, tuple)):
        return {"errorType": "unexpected_payload"}
    readable = config_section.get("readable") is True
    disabled: set[str] | None = None
    if readable:
        raw_disabled = config_section.get("disabled")
        disabled = {str(item) for item in raw_disabled} if isinstance(raw_disabled, (list, tuple)) else set()
    entries: list[dict[str, Any]] = []
    for entry in providers:
        if not isinstance(entry, Mapping):
            continue
        raw_name = entry.get("name")
        name = raw_name if isinstance(raw_name, str) and raw_name else "unknown"
        raw_health = entry.get("health")
        health_map: Mapping[str, Any] = raw_health if isinstance(raw_health, Mapping) else {}
        raw_state = health_map.get("state")
        state = raw_state if isinstance(raw_state, str) and raw_state else "unknown"
        keys_out: list[dict[str, Any]] = []
        raw_keys = health_map.get("keys")
        if isinstance(raw_keys, (list, tuple)):
            for index, key_entry in enumerate(raw_keys, 1):
                if not isinstance(key_entry, Mapping):
                    continue
                raw_status = key_entry.get("status")
                item: dict[str, Any] = {
                    "index": index,
                    "status": raw_status if isinstance(raw_status, str) and raw_status else "unknown",
                }
                for src, dst in (
                    ("category", "category"),
                    ("consecutive_failures", "consecutiveFailures"),
                    ("retry_after_seconds", "retryAfterSeconds"),
                    ("cooldown_until", "cooldownUntil"),
                    ("last_failure_at", "lastFailureAt"),
                    ("last_success_at", "lastSuccessAt"),
                ):
                    if src in key_entry and key_entry[src] is not None:
                        item[dst] = key_entry[src]
                keys_out.append(item)
        key_count = _int_or_zero(entry.get("key_count"))
        entries.append(
            {
                "name": name,
                "enabled": (name not in disabled) if disabled is not None else None,
                "available": entry.get("available") if isinstance(entry.get("available"), bool) else None,
                "keyless": entry.get("keyless") if isinstance(entry.get("keyless"), bool) else None,
                "accessModes": _str_list(entry.get("access_modes")),
                "keyConfigured": key_count > 0,
                "keyCount": key_count,
                "keyEnv": _str_list(entry.get("key_env")),
                "multiKeyEnv": _str_list(entry.get("multi_key_env")),
                "baseUrl": entry.get("base_url") if isinstance(entry.get("base_url"), str) else "",
                "health": {
                    "state": state,
                    "configuredKeys": _int_or_zero(health_map.get("configured_keys")),
                    "readyKeys": _int_or_zero(health_map.get("ready_keys")),
                    "coolingKeys": _int_or_zero(health_map.get("cooling_keys")),
                    "keys": keys_out,
                },
            }
        )
    return entries


def collect_diagnostics(
    *,
    check_search: bool = False,
    search_health: Callable[[], Mapping[str, Any]] | None = None,
    facts: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    """采集本地诊断事实。facts 可传入 doctor 已收集的 providers/cache/search/rust/quota。"""
    provided: Mapping[str, Any] = facts if isinstance(facts, Mapping) else {}
    config_section, raw_config = _collect_config()
    if secrets is not None:
        for item in _config_secret_values(raw_config):
            if item not in secrets:
                secrets.append(item)
    paths = _collect_paths(environ)
    if "providers" in provided:
        providers_raw: object = provided.get("providers")
    else:
        providers_raw = _collect_providers()
    if "cache" in provided:
        cache_raw: object = provided.get("cache")
    else:
        cache_raw = _collect_cache()
    search_raw: object = None
    if "search" in provided:
        search_raw = provided.get("search")
    elif check_search:
        if search_health is not None:
            try:
                search_raw = dict(search_health())
            except Exception as exc:
                search_raw = {"status": "error", "success": False, "errorType": type(exc).__name__}
        else:
            search_raw = _collect_search()
    if "rust" in provided:
        rust_raw: object = provided.get("rust")
    else:
        rust_raw = _collect_rust()
    if "quota" in provided:
        quota_raw: object = provided.get("quota")
    else:
        quota_raw = _collect_quota()
    return {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "version": __version__,
        "python": platform.python_version(),
        "pythonImplementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "config": config_section,
        "paths": paths,
        "providers": _normalize_providers(providers_raw, config_section),
        "cache": cache_raw,
        "quota": quota_raw,
        "search": search_raw,
        "searchChecked": bool(check_search or search_raw is not None),
        "rust": rust_raw,
    }


def _error_text(value: object, extra_secrets: Sequence[str]) -> str:
    text = redact_secrets("" if value is None else str(value), extra_secrets=extra_secrets)
    return sanitize_error(text, limit=240)


def _path_text(value: object, environ: Mapping[str, str] | None) -> str:
    if not isinstance(value, str) or not value:
        return "unknown"
    return redact_path(value, environ=environ)


def render_diagnostics_text(
    diagnostics: Mapping[str, Any],
    *,
    secrets: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """把结构化诊断事实渲染为脱敏纯文本（所有行最终统一过 redact_path/redact_secrets）。"""
    env = _env_source(environ)
    extra: list[str] = []
    for item in secrets if secrets is not None else collect_secret_values(env):
        if item not in extra:
            extra.append(item)
    if secrets is None:
        try:
            from smart3w_provider_config import load_provider_config

            for item in _config_secret_values(load_provider_config(strict=False)):
                if item not in extra:
                    extra.append(item)
        except Exception:
            pass
    data = diagnostics if isinstance(diagnostics, Mapping) else {}
    lines: list[str] = []
    lines.append("Smart3W diagnostics")
    lines.append("===================")
    lines.append(f"generatedAt: {_fmt(data.get('generatedAt'))}")
    lines.append(f"smart3wVersion: {_fmt(data.get('version'))}")
    lines.append(f"python: {_fmt(data.get('python'))} ({_fmt(data.get('pythonImplementation'))})")
    lines.append(f"platform: {_fmt(data.get('platform'))}")
    lines.append(f"machine: {_fmt(data.get('machine'))}")

    # --- config ---
    lines.append("")
    lines.append("config:")
    cfg_raw = data.get("config")
    cfg: Mapping[str, Any] = cfg_raw if isinstance(cfg_raw, Mapping) else {}
    lines.append(f"  path: {_path_text(cfg.get('path'), environ)}")
    lines.append(f"  present: {_tri(cfg.get('present'))}")
    lines.append(f"  version: {_fmt(cfg.get('version'))}")
    lines.append(f"  readable: {_tri(cfg.get('readable'))}")
    if cfg.get("errorType"):
        lines.append(f"  errorType: {_fmt(cfg.get('errorType'))}")
    default_provider = cfg.get("defaultProvider")
    lines.append(f"  defaultProvider: {_fmt(default_provider) if default_provider else '(none)'}")
    order = cfg.get("order")
    lines.append(f"  order: {_fmt(order) if order is not None else '(default)'}")
    free_order = cfg.get("freeOrder")
    lines.append(f"  freeOrder: {_fmt(free_order) if free_order is not None else '(default)'}")
    disabled = cfg.get("disabled")
    lines.append(f"  disabled: {_fmt(disabled) if disabled else '(none)'}")
    instance = cfg.get("searxngInstance")
    lines.append(f"  searxngInstance: {_fmt(instance) if instance else '(default)'}")

    # --- paths ---
    lines.append("")
    lines.append("paths:")
    paths_raw = data.get("paths")
    paths: Mapping[str, Any] = paths_raw if isinstance(paths_raw, Mapping) else {}
    for key, label in (
        ("home", "homeDir"),
        ("data", "dataDir"),
        ("configFile", "configFile"),
        ("jobState", "jobState"),
        ("quotaLedger", "quotaLedger"),
        ("providerHealth", "providerHealth"),
    ):
        lines.append(f"  {label}: {_path_text(paths.get(key), environ)}")

    # --- providers / health ---
    lines.append("")
    lines.append("providers:")
    providers = data.get("providers")
    if isinstance(providers, Mapping):
        err = providers.get("errorType") or "unavailable"
        lines.append(f"  unavailable (errorType: {_fmt(err)})")
    elif isinstance(providers, (list, tuple)):
        entries = [entry for entry in providers if isinstance(entry, Mapping)]
        if not entries:
            lines.append("  (none)")
        else:
            key_configured = sum(1 for entry in entries if entry.get("keyConfigured") is True)
            cooling_providers = 0
            for entry in entries:
                health_map = entry.get("health")
                if isinstance(health_map, Mapping) and _int_or_zero(health_map.get("coolingKeys")) > 0:
                    cooling_providers += 1
            lines.append(
                f"  summary: total={len(entries)} keyConfigured={key_configured} coolingProviders={cooling_providers}"
            )
            for entry in entries:
                key_env = entry.get("keyEnv")
                multi_env = entry.get("multiKeyEnv")
                lines.append(
                    f"  - {_fmt(entry.get('name'))}: enabled={_tri(entry.get('enabled'))}"
                    f" available={_tri(entry.get('available'))} keyless={_tri(entry.get('keyless'))}"
                    f" accessModes={_fmt(entry.get('accessModes'))}"
                    f" keyConfigured={_tri(entry.get('keyConfigured'))} keyCount={_fmt(entry.get('keyCount'))}"
                    f" keyEnv={_fmt(key_env) if key_env else '(none)'}"
                    f" multiKeyEnv={_fmt(multi_env) if multi_env else '(none)'}"
                )
                base_url = entry.get("baseUrl")
                if base_url:
                    lines.append(f"    baseUrl: {_fmt(base_url)}")
                health_map = entry.get("health")
                health: Mapping[str, Any] = health_map if isinstance(health_map, Mapping) else {}
                lines.append(
                    f"    health: state={_fmt(health.get('state'))}"
                    f" configuredKeys={_fmt(health.get('configuredKeys'))}"
                    f" readyKeys={_fmt(health.get('readyKeys'))}"
                    f" coolingKeys={_fmt(health.get('coolingKeys'))}"
                )
                key_states = health.get("keys")
                if isinstance(key_states, (list, tuple)):
                    for key_state in key_states:
                        if not isinstance(key_state, Mapping):
                            continue
                        parts = [f"status={_fmt(key_state.get('status'))}"]
                        for field, label in (
                            ("category", "category"),
                            ("consecutiveFailures", "consecutiveFailures"),
                            ("retryAfterSeconds", "retryAfterSeconds"),
                            ("cooldownUntil", "cooldownUntil"),
                            ("lastFailureAt", "lastFailureAt"),
                            ("lastSuccessAt", "lastSuccessAt"),
                        ):
                            if key_state.get(field) is not None:
                                parts.append(f"{label}={_fmt(key_state.get(field))}")
                        lines.append(f"    key#{_fmt(key_state.get('index'))}: " + " ".join(parts))
    else:
        lines.append("  not collected")

    # --- cache ---
    lines.append("")
    lines.append("cache:")
    cache = data.get("cache")
    if isinstance(cache, Mapping):
        if "error" in cache and "persistent_cache_enabled" not in cache and "events" not in cache:
            lines.append(f"  unavailable (errorType: {_fmt(cache.get('error'))})")
        else:
            lines.append(f"  persistentCacheEnabled: {_tri(cache.get('persistent_cache_enabled'))}")
            lines.append(f"  startedAt: {_fmt(cache.get('started_at'))}")
            events = cache.get("events")
            lines.append(f"  events: {_fmt(events) if events is not None else '(none)'}")
            rates = cache.get("rates")
            lines.append(f"  rates: {_fmt(rates) if rates is not None else '(none)'}")
            if "store" in cache:
                lines.append(f"  store: {_fmt(cache.get('store'))}")
            if cache.get("store_error"):
                lines.append(f"  storeError: {_fmt(cache.get('store_error'))}")
    elif cache is None:
        lines.append("  not collected")
    else:
        lines.append(f"  unavailable (errorType: {_fmt(type(cache).__name__)})")

    # --- quota / provider_usage ledger ---
    lines.append("")
    lines.append("quota:")
    quota = data.get("quota")
    if isinstance(quota, Mapping) and "readable" not in quota and "error" in quota:
        lines.append(f"  unavailable (errorType: {_fmt(quota.get('error'))})")
    elif isinstance(quota, Mapping):
        lines.append(f"  readable: {_tri(quota.get('readable'))}")
        lines.append(
            f"  source: {_fmt(quota.get('source'))} estimateOnly={_tri(quota.get('estimate_only'))}"
            f" official={_tri(quota.get('official'))}"
        )
        if quota.get("readable") is False:
            lines.append("  error: ledger_unreadable")
        if quota.get("notice"):
            lines.append(f"  notice: {_fmt(quota.get('notice'))}")
        items = quota.get("items")
        if isinstance(items, (list, tuple)):
            if not items:
                lines.append("  items: (none)")
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                quota_parts: list[str] = []
                for field, label in (
                    ("provider", "provider"),
                    ("label", "label"),
                    ("used", "used"),
                    ("limit", "limit"),
                    ("remaining", "remaining"),
                    ("unit", "unit"),
                    ("period", "period"),
                    ("over_limit", "overLimit"),
                    ("next_reset_local", "nextResetLocal"),
                ):
                    value = item.get(field)
                    if value is not None:
                        quota_parts.append(f"{label}={_fmt(value)}")
                lines.append("  - " + " ".join(quota_parts))
        else:
            lines.append("  items: (none)")
    elif quota is None:
        lines.append("  not collected")
    else:
        lines.append(f"  unavailable (errorType: {_fmt(type(quota).__name__)})")

    # --- search (optional, only when check_search) ---
    lines.append("")
    lines.append("search:")
    if not data.get("searchChecked"):
        lines.append("  skipped (check_search=false)")
    else:
        search = data.get("search")
        if isinstance(search, Mapping):
            lines.append(f"  status: {_fmt(search.get('status'))}")
            lines.append(f"  success: {_tri(search.get('success'))}")
            if search.get("instance") is not None:
                lines.append(f"  instance: {_fmt(search.get('instance'))}")
            if search.get("result_count") is not None:
                lines.append(f"  resultCount: {_fmt(search.get('result_count'))}")
            unresponsive = search.get("unresponsive_engines")
            if unresponsive:
                lines.append(f"  unresponsiveEngines: {_fmt(unresponsive)}")
            if search.get("error") is not None:
                lines.append(f"  error: {_error_text(search.get('error'), extra)}")
            if search.get("errorType"):
                lines.append(f"  errorType: {_fmt(search.get('errorType'))}")
        elif search is None:
            lines.append("  skipped (check_search=false)")
        else:
            lines.append(f"  unavailable (errorType: {_fmt(type(search).__name__)})")

    # --- rust (optional) ---
    lines.append("")
    lines.append("rust:")
    rust = data.get("rust")
    if isinstance(rust, Mapping):
        lines.append(f"  available: {_tri(rust.get('available'))}")
        if rust.get("mode") is not None:
            lines.append(f"  mode: {_fmt(rust.get('mode'))}")
        if rust.get("path"):
            lines.append(f"  path: {_path_text(rust.get('path'), environ)}")
        if rust.get("info") is not None:
            lines.append(f"  info: {_fmt(rust.get('info'))}")
        if rust.get("error") is not None:
            lines.append(f"  error: {_error_text(rust.get('error'), extra)}")
        if rust.get("errorType"):
            lines.append(f"  errorType: {_fmt(rust.get('errorType'))}")
    else:
        lines.append("  not collected")

    raw = "\n".join(lines) + "\n"
    raw = redact_path(raw, environ=environ)
    return redact_secrets(raw, extra_secrets=extra)


def export_diagnostics(
    *,
    check_search: bool = False,
    search_health: Callable[[], Mapping[str, Any]] | None = None,
    facts: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """采集本地诊断事实并返回脱敏文本（不发起网络搜索，除非 check_search=True）。"""
    env = _env_source(environ)
    secrets = collect_secret_values(env)
    diagnostics = collect_diagnostics(
        check_search=check_search,
        search_health=search_health,
        facts=facts,
        environ=environ,
        secrets=secrets,
    )
    return render_diagnostics_text(diagnostics, secrets=secrets, environ=environ)


def build_diagnostics_text(
    doctor_result: Mapping[str, Any] | None = None,
    *,
    check_search: bool | None = None,
    search_health: Callable[[], Mapping[str, Any]] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """从 doctor 结果（或空）生成脱敏诊断文本。"""
    facts = doctor_result if isinstance(doctor_result, Mapping) else None
    if check_search is None:
        check_search = bool(facts is not None and "search" in facts)
    return export_diagnostics(
        check_search=bool(check_search),
        search_health=search_health,
        facts=facts,
        environ=environ,
    )
