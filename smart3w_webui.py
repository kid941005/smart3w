"""Smart3W 搜索 API 管理台（/ui）：排序、免费优先、启用开关、密钥与连通性测试。

管理页与 MCP 共享同一个服务进程和静态 Bearer 认证配置，但不复用 MCP 的 Authorization
请求头：浏览器登录后使用 HttpOnly + SameSite=Strict 的短期会话 Cookie；所有写操作和
登录请求还要求 X-Smart3W-UI: 1 头，避免跨站表单提交。API 响应永不返回密钥明文。
"""

from __future__ import annotations

import functools
import json
import os
import secrets
import threading
import time
from typing import Any, Awaitable, Callable

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route

from smart3w_activity import activity_snapshot
from smart3w_auth import (
    OWNER_LOCAL,
    AuthRateLimiter,
    TokenRegistry,
    current_owner,
    reset_owner,
    set_owner,
)
from smart3w_cache_metrics import snapshot as cache_metrics_snapshot
from smart3w_fetch_cache import PersistentFetchCache
from smart3w_fetch_utils import DEFAULT_CACHE_SIZE
from smart3w_provider_config import (
    DEFAULT_SEARCH_PROVIDER,
    DEFAULT_SEARXNG_INSTANCE,
    PROVIDER_NAMES,
    SEARXNG,
    ProviderConfigError,
    ProviderKeyDuplicate,
    ProviderKeyNotFound,
    add_provider_key,
    canonical_provider,
    effective_priority_order,
    load_provider_config,
    provider_config_path,
    remove_provider_key,
    set_default_provider,
    set_free_providers,
    set_provider_enabled,
    set_provider_order,
    set_searxng_instance,
)
from smart3w_provider_meta import provider_display_meta
from smart3w_provider_usage import query_all_usage
from smart3w_quota_ledger import local_quota_state
from smart3w_runtime_settings import (
    RuntimeSettingsError,
    get_runtime_setting,
    runtime_settings_state,
    set_runtime_settings,
)
from smart3w_search_providers import (
    ProviderError,
    free_provider_chain,
    get_provider_health_store,
    key_fingerprint,
    provider_access_modes,
    provider_anonymous_fingerprint,
    provider_key_entries,
    provider_keyless_capable,
    test_provider_connection,
)
from smart3w_webui_page import PAGE_HTML

UI_CSRF_HEADER = "x-smart3w-ui"
UI_CSRF_VALUE = "1"
UI_COOKIE_PATH = "/ui"
MAX_JSON_BODY = 64 * 1024
MAX_LOGIN_BODY = 8 * 1024

PROVIDER_META: dict[str, dict[str, str]] = provider_display_meta()
# 旧形状展示元数据（label/description/docs_url/accent/monogram），由 smart3w_provider_meta 派生。


class WebUISessionCapacityError(RuntimeError):
    """全表会话容量已满，且当前 owner 没有可淘汰的自有会话。"""


class WebUISessionStore:
    """进程内管理台会话表：随机 token、创建时固定 TTL 的绝对过期、按 owner 的容量上限与显式撤销。

    过期语义：会话只在 create 时写入 `expires_at = created_at + ttl_seconds`，
    访问/验证不会滑动续期；到期后由 owner_for/create 惰性清理。

    容量语义：
    - 每个 owner 最多保留 `max_sessions` 个活跃会话，超出时只淘汰该 owner
      最早到期的会话；
    - 全表上限 `max_total_sessions`（默认 `max_sessions * 8`，用于内存保护）。
      全表已满时仍只淘汰当前 owner 自己的旧会话；若当前 owner 没有自有会话
      可淘汰，则拒绝新建并抛出 WebUISessionCapacityError，绝不驱逐其他 owner。
    """

    COOKIE_NAME = "smart3w_ui_session"

    def __init__(
        self,
        ttl_seconds: int = 12 * 3600,
        max_sessions: int = 128,
        clock: Callable[[], float] | None = None,
        max_total_sessions: int | None = None,
    ) -> None:
        try:
            ttl = int(ttl_seconds)
        except (TypeError, ValueError):
            ttl = 12 * 3600
        try:
            limit = int(max_sessions)
        except (TypeError, ValueError):
            limit = 128
        self.ttl_seconds = max(60, min(ttl, 7 * 24 * 3600))
        self.max_sessions = max(1, min(limit, 4096))
        if max_total_sessions is None:
            total_limit = self.max_sessions * 8
        else:
            try:
                total_limit = int(max_total_sessions)
            except (TypeError, ValueError):
                total_limit = self.max_sessions * 8
        # 全表上限至少容纳单个 owner 的配额；上限 65536 防止配置异常放大内存。
        self.max_total_sessions = max(self.max_sessions, min(total_limit, 65536))
        self._clock = clock or time.time
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _purge_locked(self, now: float) -> None:
        expired = [token for token, item in self._sessions.items() if item["expires_at"] <= now]
        for token in expired:
            self._sessions.pop(token, None)

    def _owned_locked(self, owner: str) -> list[str]:
        return [token for token, item in self._sessions.items() if item["owner"] == owner]

    def _evict_oldest_locked(self, tokens: list[str]) -> None:
        # 同 TTL 下 expires_at 相同时按插入顺序取最早创建者（dict 保序，min 取首个）。
        victim = min(tokens, key=lambda token: self._sessions[token]["expires_at"])
        self._sessions.pop(victim, None)

    def create(self, owner: str) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        owner = str(owner)
        with self._lock:
            self._purge_locked(now)
            owned = self._owned_locked(owner)
            if len(owned) >= self.max_sessions:
                self._evict_oldest_locked(owned)
                owned = self._owned_locked(owner)
            if len(self._sessions) >= self.max_total_sessions:
                if not owned:
                    raise WebUISessionCapacityError("WebUI 会话容量已满")
                self._evict_oldest_locked(owned)
            self._sessions[token] = {
                "owner": owner,
                "created_at": now,
                "expires_at": now + self.ttl_seconds,
            }
        return token

    def owner_for(self, token: str) -> str | None:
        if not token:
            return None
        now = self._clock()
        with self._lock:
            item = self._sessions.get(token)
            if item is None:
                return None
            if item["expires_at"] <= now:
                self._sessions.pop(token, None)
                return None
            return str(item["owner"])

    def revoke(self, token: str) -> None:
        if token:
            with self._lock:
                self._sessions.pop(token, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _normalized_path(scope: dict[str, Any]) -> str:
    """返回挂载点内的应用路径；Starlette 子应用中间件仍能看到完整 path 和 root_path。"""
    path = scope.get("path") or "/"
    if not isinstance(path, str):
        path = str(path)
    if not path.startswith("/"):
        path = "/" + path
    root = scope.get("root_path") or ""
    if isinstance(root, str) and root not in ("", "/"):
        prefix = root.rstrip("/")
        if path == prefix:
            return "/"
        if path.startswith(prefix + "/"):
            return path[len(prefix) :] or "/"
    return path


def _cookie_value(header_value: bytes | str | None, name: str) -> str:
    if not header_value:
        return ""
    text = header_value.decode("latin-1") if isinstance(header_value, bytes) else header_value
    for chunk in text.split(";"):
        key, sep, value = chunk.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"')
    return ""


def _is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def _error_response(status: int, error_code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"success": False, "error": error_code.lower(), "error_code": error_code, "message": message},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


class _HTTPProblem(Exception):
    def __init__(self, status: int, error_code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = error_code
        self.message = message


def _api(handler: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
    @functools.wraps(handler)
    async def wrapped(request: Request) -> Response:
        try:
            response = await handler(request)
            response.headers.setdefault("Cache-Control", "no-store")
            return response
        except _HTTPProblem as exc:
            return _error_response(exc.status, exc.error_code, exc.message)
        except ProviderKeyNotFound as exc:
            return _error_response(404, "KEY_NOT_FOUND", str(exc))
        except ProviderKeyDuplicate as exc:
            return _error_response(409, "KEY_DUPLICATE", str(exc))
        except RuntimeSettingsError as exc:
            return _error_response(400, "INVALID_ARGUMENT", str(exc))
        except ProviderConfigError as exc:
            return _error_response(409, "CONFIG_ERROR", str(exc))
        except ProviderError as exc:
            code = str(getattr(exc, "code", "") or "PROVIDER_ERROR")
            status = 404 if code in ("UNKNOWN_PROVIDER", "KEY_NOT_FOUND") else 400
            return _error_response(status, code, str(exc))

    return wrapped


async def _read_json_body(request: Request, max_bytes: int = MAX_JSON_BODY) -> dict[str, Any]:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != "application/json":
        raise _HTTPProblem(415, "UNSUPPORTED_MEDIA_TYPE", "请求必须使用 application/json")
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_bytes:
                raise _HTTPProblem(413, "PAYLOAD_TOO_LARGE", "请求体过大")
        except ValueError:
            raise _HTTPProblem(400, "INVALID_REQUEST", "Content-Length 无效") from None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise _HTTPProblem(413, "PAYLOAD_TOO_LARGE", "请求体过大")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw.strip():
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _HTTPProblem(400, "INVALID_JSON", "请求体不是有效的 JSON") from None
    if not isinstance(payload, dict):
        raise _HTTPProblem(400, "INVALID_REQUEST", "请求体必须是 JSON 对象")
    return payload


def _require_provider_name(value: object) -> str:
    name = canonical_provider(value)
    if name not in PROVIDER_NAMES:
        raise _HTTPProblem(404, "UNKNOWN_PROVIDER", f"未知 provider: {value}")
    return name


def _cache_metrics_state() -> dict[str, Any]:
    """返回进程内抓取指标与（启用时）持久共享缓存的跨进程累计指标。"""
    store = None
    try:
        store = PersistentFetchCache.from_env(
            max_entries=int(get_runtime_setting("cache_max_entries", DEFAULT_CACHE_SIZE))
        )
    except Exception:  # noqa: BLE001 - 观测面板不能阻断管理台
        store = None
    return cache_metrics_snapshot(store)


def build_ui_state(version: str = "") -> dict[str, Any]:
    """组装管理台状态；只包含密钥掩码、来源与健康摘要，绝不包含密钥明文。"""
    config_error = ""
    try:
        config = load_provider_config(strict=True)
    except ProviderConfigError as exc:
        config_error = str(exc)
        config = load_provider_config(strict=False)
    priority = effective_priority_order(config)
    disabled = set(config.get("disabled") or [])
    raw_env_free = (os.environ.get("SMART3W_SEARCH_FREE_PROVIDERS") or "").strip()
    if config.get("free_order") is not None:
        free_source = "webui"
    elif raw_env_free:
        free_source = "env"
    else:
        free_source = "default"
    free_list = free_provider_chain() if not config_error else list(config.get("free_order") or [SEARXNG])
    env_provider = (
        os.environ.get("SMART3W_SEARCH_PROVIDER") or DEFAULT_SEARCH_PROVIDER
    ).strip().lower() or DEFAULT_SEARCH_PROVIDER
    webui_default = config.get("default_provider")
    strategy_mode = str(webui_default) if webui_default else env_provider
    raw_env_instance = (os.environ.get("SEARXNG_INSTANCE") or "").strip()
    saved_instance = config.get("searxng_instance")
    if isinstance(saved_instance, str) and saved_instance.strip():
        instance_source = "webui"
    elif raw_env_instance:
        instance_source = "env"
    else:
        instance_source = "default"
    effective_instance = saved_instance or raw_env_instance or DEFAULT_SEARXNG_INSTANCE
    health = get_provider_health_store()
    providers: list[dict[str, Any]] = []
    for name in priority:
        meta = PROVIDER_META[name]
        is_external = name != SEARXNG
        keys: list[dict[str, Any]] = []
        if is_external:
            try:
                keys = provider_key_entries(name, health=health)
            except ProviderError:
                keys = []
        provider = _provider_object(name)
        key_envs = list(provider.key_envs) if provider is not None else []
        multi_envs = list(provider.multi_key_envs) if provider is not None else []
        keyless = bool(is_external and provider_keyless_capable(name))
        providers.append(
            {
                "name": name,
                **meta,
                "enabled": name not in disabled,
                "free": name in free_list,
                "available": True if not is_external else bool(keys or keyless),
                "keyless": keyless,
                "access_modes": provider_access_modes(name),
                "anonymous_fingerprint": provider_anonymous_fingerprint(name) if keyless else "",
                "endpoint": provider.base_url if provider is not None else effective_instance,
                "key_envs": key_envs,
                "multi_key_envs": multi_envs,
                "keys": keys,
                "key_count": len(keys),
                "supports_keys": is_external,
            }
        )
    return {
        "version": version,
        "config_error": config_error,
        "config_file": str(provider_config_path()),
        "order": priority,
        "order_source": "webui" if config.get("order") is not None else "default",
        "free": {
            "providers": free_list,
            "source": free_source,
            "env_value": raw_env_free,
        },
        "strategy": {
            "mode": strategy_mode,
            "source": "webui" if webui_default else "env",
            "env_provider": env_provider,
            "webui_default": webui_default,
        },
        "searxng": {
            "effective": effective_instance,
            "webui_value": saved_instance if isinstance(saved_instance, str) else None,
            "env_value": raw_env_instance,
            "default": DEFAULT_SEARXNG_INSTANCE,
            "source": instance_source,
        },
        "runtime": runtime_settings_state(),
        "local_quota": local_quota_state(),
        "cache_metrics": _cache_metrics_state(),
        "activity": activity_snapshot(limit=20, owner=current_owner()),
        "providers": providers,
    }


def _provider_object(name: str) -> Any:
    if name == SEARXNG:
        return None
    from smart3w_search_providers import PROVIDERS

    return PROVIDERS.get(name)


async def _mutate_and_build_state(version: str, mutation: Callable[[], Any]) -> dict[str, Any]:
    """在工作线程执行配置写入并生成状态快照，避免文件/状态读取阻塞事件循环。"""

    def run() -> dict[str, Any]:
        mutation()
        state = build_ui_state(version)
        # 能执行到这里的写接口都已通过 _require_admin，回传管理员角色以保持前端状态一致。
        state["role"] = "admin"
        state["can_manage"] = True
        return state

    return await run_in_threadpool(run)


class WebUISecurityMiddleware:
    """保护 /ui 挂载点下的 API：Cookie/Bearer 认证、CSRF 头和按 owner 限流。"""

    def __init__(
        self,
        app: Any,
        *,
        registry: TokenRegistry,
        limiter: AuthRateLimiter | None,
        sessions: WebUISessionStore,
        allow_insecure: bool = False,
    ) -> None:
        self.app = app
        self.registry = registry
        self.limiter = limiter
        self.sessions = sessions
        self.allow_insecure = allow_insecure

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = _normalized_path(scope)
        method = str(scope.get("method") or "GET").upper()
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1") for key, value in (scope.get("headers") or [])
        }
        public_page = path == "/" and method in ("GET", "HEAD")
        login = path == "/api/login" and method == "POST"
        if public_page or login or method == "OPTIONS":
            await self.app(scope, receive, send)
            return
        owner: str | None = None
        if "authorization" in headers:
            raw = headers["authorization"].strip()
            token = raw[7:].strip() if raw.lower().startswith("bearer ") else ""
            owner = self.registry.owner_for(token) if token else None
        else:
            token = _cookie_value(headers.get("cookie"), self.sessions.COOKIE_NAME)
            owner = self.sessions.owner_for(token) if token else None
        if owner is None and len(self.registry) == 0 and self.allow_insecure:
            owner = OWNER_LOCAL
        if owner is None:
            message = "需要登录管理台或提供有效的 Bearer token"
            response = _error_response(401, "UI_AUTH_REQUIRED", message)
            await response(scope, receive, send)
            return
        scope["smart3w_ui_admin"] = bool(
            owner == OWNER_LOCAL and len(self.registry) == 0 and self.allow_insecure
        ) or self.registry.is_admin_owner(owner)
        if method not in ("GET", "HEAD", "OPTIONS"):
            ui_header = headers.get(UI_CSRF_HEADER, "").strip()
            if ui_header != UI_CSRF_VALUE:
                response = _error_response(403, "CSRF_REQUIRED", "缺少 X-Smart3W-UI: 1 请求头")
                await response(scope, receive, send)
                return
        if self.limiter is not None and not self.limiter.allow(owner):
            response = _error_response(429, "RATE_LIMITED", "请求过于频繁，请稍后再试")
            response.headers["Retry-After"] = "60"
            await response(scope, receive, send)
            return
        owner_token = set_owner(owner)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_owner(owner_token)


def _page_response(version: str) -> HTMLResponse:
    """渲染管理台页面（/ui 与 /ui/ 共用；登录态由页面脚本调用 API 判断）。"""
    nonce = secrets.token_urlsafe(18)
    html = PAGE_HTML.replace("__CSP_NONCE__", nonce).replace("__SMART3W_VERSION__", version)
    response = HTMLResponse(html)
    response.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


def _page_endpoint(version: str) -> Callable[[Request], HTMLResponse]:
    def _page(request: Request) -> HTMLResponse:
        return _page_response(version)

    return _page


def _make_routes(
    *,
    registry: TokenRegistry,
    sessions: WebUISessionStore,
    login_limiter: AuthRateLimiter | None,
    allow_insecure: bool,
    version: str,
) -> list[Route]:
    def _session_cookie(request: Request) -> str:
        return _cookie_value(request.headers.get("cookie"), sessions.COOKIE_NAME)

    def _page(request: Request) -> HTMLResponse:
        return _page_response(version)

    def _require_admin(request: Request) -> None:
        if not request.scope.get("smart3w_ui_admin"):
            raise _HTTPProblem(403, "FORBIDDEN", "需要管理员 token 才能修改全局配置或查询用量")

    @_api
    async def _login(request: Request) -> Response:
        if request.headers.get(UI_CSRF_HEADER, "").strip() != UI_CSRF_VALUE:
            raise _HTTPProblem(403, "CSRF_REQUIRED", "缺少 X-Smart3W-UI: 1 请求头")
        body = await _read_json_body(request, MAX_LOGIN_BODY)
        client_ip = request.client.host if request.client else "unknown"
        token = body.get("token")
        if not isinstance(token, str) or not token.strip():
            raise _HTTPProblem(400, "INVALID_REQUEST", "请输入访问 Token")
        if len(registry) == 0:
            if allow_insecure:
                return JSONResponse({"success": True, "insecure": True})
            raise _HTTPProblem(401, "AUTH_REQUIRED", "服务尚未配置 SMART3W_AUTH_TOKEN")
        owner = registry.owner_for(token.strip())
        if owner is None:
            # 失败尝试按来源 IP 计数，仅用于阻止针对同一来源的暴力枚举；
            # 有效 token 使用独立 owner 桶，避免匿名失败耗尽管理员登录额度。
            if login_limiter is not None and not login_limiter.allow("login-ip:" + client_ip):
                response = _error_response(429, "RATE_LIMITED", "登录尝试过于频繁，请稍后再试")
                response.headers["Retry-After"] = "60"
                return response
            raise _HTTPProblem(401, "INVALID_TOKEN", "Token 无效，请检查后重试")
        if login_limiter is not None and not login_limiter.allow("login-owner:" + owner):
            response = _error_response(429, "RATE_LIMITED", "登录尝试过于频繁，请稍后再试")
            response.headers["Retry-After"] = "60"
            return response
        try:
            session_token = sessions.create(owner)
        except WebUISessionCapacityError:
            raise _HTTPProblem(503, "SESSION_CAPACITY", "管理台会话容量已满，请稍后再试") from None
        response = JSONResponse({"success": True})
        response.set_cookie(
            sessions.COOKIE_NAME,
            session_token,
            max_age=sessions.ttl_seconds,
            path=UI_COOKIE_PATH,
            httponly=True,
            samesite="strict",
            secure=_is_https(request),
        )
        return response

    @_api
    async def _logout(request: Request) -> Response:
        token = _session_cookie(request)
        if token:
            sessions.revoke(token)
        response = JSONResponse({"success": True})
        response.delete_cookie(
            sessions.COOKIE_NAME,
            path=UI_COOKIE_PATH,
            httponly=True,
            samesite="strict",
            secure=_is_https(request),
        )
        return response

    @_api
    async def _state(request: Request) -> Response:
        state = await run_in_threadpool(build_ui_state, version)
        can_manage = bool(request.scope.get("smart3w_ui_admin"))
        state = {**state, "role": "admin" if can_manage else "viewer", "can_manage": can_manage}
        return JSONResponse(state)

    @_api
    async def _order(request: Request) -> Response:
        _require_admin(request)
        body = await _read_json_body(request)
        order = body.get("order")
        if not isinstance(order, list):
            raise _HTTPProblem(400, "INVALID_REQUEST", "order 必须是 provider 名称数组")
        state = await _mutate_and_build_state(version, lambda: set_provider_order(order))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _default_provider(request: Request) -> Response:
        _require_admin(request)
        body = await _read_json_body(request)
        value = body.get("value")
        if not isinstance(value, str) or not value.strip():
            raise _HTTPProblem(400, "INVALID_REQUEST", "value 不能为空")
        state = await _mutate_and_build_state(version, lambda: set_default_provider(value))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _free_providers(request: Request) -> Response:
        _require_admin(request)
        body = await _read_json_body(request)
        names = body.get("providers")
        if not isinstance(names, list):
            raise _HTTPProblem(400, "INVALID_REQUEST", "providers 必须是 provider 名称数组")
        state = await _mutate_and_build_state(version, lambda: set_free_providers(names))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _searxng_instance(request: Request) -> Response:
        _require_admin(request)
        body = await _read_json_body(request)
        if "url" not in body:
            raise _HTTPProblem(400, "INVALID_REQUEST", "缺少 url 字段")
        url = body.get("url")
        if url is not None and not isinstance(url, str):
            raise _HTTPProblem(400, "INVALID_REQUEST", "url 必须是字符串或 null")
        state = await _mutate_and_build_state(version, lambda: set_searxng_instance(url))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _runtime_settings(request: Request) -> Response:
        _require_admin(request)
        body = await _read_json_body(request)
        if "updates" not in body:
            raise _HTTPProblem(400, "INVALID_REQUEST", "缺少 updates 字段")
        updates = body.get("updates")
        if not isinstance(updates, dict):
            raise _HTTPProblem(400, "INVALID_REQUEST", "updates 必须是对象")
        state = await _mutate_and_build_state(version, lambda: set_runtime_settings(updates))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _provider_usage(request: Request) -> Response:
        _require_admin(request)
        # 仅查询官方只读用量/余额端点；结果不包含密钥明文，不写入任何缓存或搜索状态。
        await _read_json_body(request)
        usage = await run_in_threadpool(query_all_usage)
        return JSONResponse({"success": True, "usage": usage})

    @_api
    async def _provider_enabled(request: Request) -> Response:
        _require_admin(request)
        name = _require_provider_name(request.path_params.get("provider"))
        body = await _read_json_body(request)
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise _HTTPProblem(400, "INVALID_REQUEST", "enabled 必须是布尔值")
        state = await _mutate_and_build_state(version, lambda: set_provider_enabled(name, enabled))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _add_key(request: Request) -> Response:
        _require_admin(request)
        name = _require_provider_name(request.path_params.get("provider"))
        if name == SEARXNG:
            raise _HTTPProblem(400, "KEY_NOT_APPLICABLE", "SearXNG 不使用 API Key")
        body = await _read_json_body(request)
        raw_key = body.get("key")
        if not isinstance(raw_key, str):
            raise _HTTPProblem(400, "INVALID_REQUEST", "key 必须是字符串")
        cleaned = raw_key.strip()
        if not cleaned:
            raise _HTTPProblem(400, "INVALID_REQUEST", "请输入 API Key")
        if len(cleaned) > 8192 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise _HTTPProblem(400, "INVALID_KEY", "API Key 格式无效")
        fingerprint = key_fingerprint(name, cleaned)

        def add_key() -> None:
            existing = provider_key_entries(name)
            if any(item.get("fingerprint") == fingerprint for item in existing):
                raise _HTTPProblem(409, "KEY_DUPLICATE", "该 API Key 已存在（环境变量或 WebUI 配置），无需重复添加")
            # 判重与追加必须在 provider config 同一把锁内，不能让并发请求先判空再依次写入。
            add_provider_key(name, cleaned, reject_duplicate=True)

        state = await _mutate_and_build_state(version, add_key)
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _delete_key(request: Request) -> Response:
        _require_admin(request)
        name = _require_provider_name(request.path_params.get("provider"))
        if name == SEARXNG:
            raise _HTTPProblem(400, "KEY_NOT_APPLICABLE", "SearXNG 不使用 API Key")
        fingerprint = str(request.path_params.get("fingerprint") or "").strip()
        state = await _mutate_and_build_state(version, lambda: remove_provider_key(name, fingerprint))
        return JSONResponse({"success": True, "state": state})

    @_api
    async def _test_provider(request: Request) -> Response:
        _require_admin(request)
        name = _require_provider_name(request.path_params.get("provider"))
        body = await _read_json_body(request)
        fingerprint = body.get("fingerprint", "")
        if fingerprint is None:
            fingerprint = ""
        if not isinstance(fingerprint, str):
            raise _HTTPProblem(400, "INVALID_REQUEST", "fingerprint 必须是字符串")
        fingerprint = fingerprint.strip()
        if fingerprint and (len(fingerprint) != 16 or any(ch not in "0123456789abcdef" for ch in fingerprint)):
            raise _HTTPProblem(400, "INVALID_REQUEST", "fingerprint 格式无效")
        if name == SEARXNG and fingerprint:
            raise _HTTPProblem(400, "KEY_NOT_APPLICABLE", "SearXNG 不使用 API Key")
        result = await run_in_threadpool(test_provider_connection, name, fingerprint)
        return JSONResponse(result)

    return [
        Route("/", _page, methods=["GET"]),
        Route("/api/login", _login, methods=["POST"]),
        Route("/api/logout", _logout, methods=["POST"]),
        Route("/api/state", _state, methods=["GET"]),
        Route("/api/order", _order, methods=["POST"]),
        Route("/api/default-provider", _default_provider, methods=["POST"]),
        Route("/api/free-providers", _free_providers, methods=["POST"]),
        Route("/api/searxng-instance", _searxng_instance, methods=["POST"]),
        Route("/api/runtime-settings", _runtime_settings, methods=["POST"]),
        Route("/api/provider-usage/query", _provider_usage, methods=["POST"]),
        Route("/api/providers/{provider}/enabled", _provider_enabled, methods=["POST"]),
        Route("/api/providers/{provider}/keys", _add_key, methods=["POST"]),
        Route("/api/providers/{provider}/keys/{fingerprint}", _delete_key, methods=["DELETE"]),
        Route("/api/providers/{provider}/test", _test_provider, methods=["POST"]),
    ]


def build_webui_app(
    *,
    registry: TokenRegistry,
    limiter: AuthRateLimiter | None = None,
    sessions: WebUISessionStore | None = None,
    login_limiter: AuthRateLimiter | None = None,
    allow_insecure: bool = False,
    version: str = "",
) -> Starlette:
    # 不要用 or：WebUISessionStore 定义了 __len__，空会话表为假值，会丢弃 attach_webui 传入的配置。
    store = sessions if sessions is not None else WebUISessionStore()
    routes = _make_routes(
        registry=registry,
        sessions=store,
        login_limiter=login_limiter,
        allow_insecure=allow_insecure,
        version=version,
    )
    app = Starlette(routes=routes)
    app.state.webui_sessions = store
    app.add_middleware(
        WebUISecurityMiddleware,
        registry=registry,
        limiter=limiter,
        sessions=store,
        allow_insecure=allow_insecure,
    )
    return app


def attach_webui(
    app: Any,
    *,
    registry: TokenRegistry,
    limiter: AuthRateLimiter | None = None,
    allow_insecure: bool = False,
    version: str = "",
) -> Starlette:
    """把管理台挂载到 MCP Starlette 应用的 /ui 下；返回管理台子应用。"""
    router = getattr(app, "router", None)
    routes = getattr(router, "routes", None)
    if routes is None or not hasattr(routes, "append"):
        raise TypeError("attach_webui 需要带 router.routes 的 Starlette 应用")
    if any(getattr(route, "path", "") == "/ui" for route in routes):
        raise RuntimeError("/ui 已挂载")
    sessions = WebUISessionStore(
        ttl_seconds=_env_int("SMART3W_UI_SESSION_TTL", 12 * 3600, 60, 7 * 24 * 3600),
        max_sessions=_env_int("SMART3W_UI_MAX_SESSIONS", 128, 1, 4096),
    )
    login_limiter = AuthRateLimiter(_env_int("SMART3W_UI_LOGIN_RATE_LIMIT", 10, 1, 1000))
    ui_app = build_webui_app(
        registry=registry,
        limiter=limiter,
        sessions=sessions,
        login_limiter=login_limiter,
        allow_insecure=allow_insecure,
        version=version,
    )
    # 显式提供无尾斜杠入口，避免 Mount 在反代/TLS 终止场景下 307 到 http://host/ui/。
    # 页面自身是自包含的，脚本按当前路径推导 BASE，可直接在 /ui 渲染登录/控制台视图。
    routes.append(Route("/ui", _page_endpoint(version), methods=["GET"]))
    routes.append(Mount("/ui", app=ui_app))
    return ui_app
