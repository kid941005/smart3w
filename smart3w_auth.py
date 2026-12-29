"""最小 Bearer 鉴权、调用者身份与请求级资源预算。

设计目标（对应 P0-1 / P0-2）：

- 公网部署（SMART3W_ALLOW_PUBLIC=1 或绑定非回环地址）必须配置
  `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS`，否则启动直接失败，
  避免无鉴权实例被暴露。
- 每个 token 映射为稳定 owner id（sha256 前 12 位十六进制）。后台任务、
  浏览器 profile 与限流都按 owner 隔离；本地/stdio 调用统一使用 `local`。
- 鉴权在 ASGI 中间件完成，不依赖 MCP SDK 的 OAuth 设施；中间件同时设置
  本轮 HTTP 请求的截止时间，工具层据此收紧子进程超时。
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import os
import threading
import time
from collections import deque
from typing import Iterable, Mapping

OWNER_LOCAL = "local"
MIN_TOKEN_LENGTH = 16
DEFAULT_RATE_LIMIT = 600  # 每个 token 每分钟请求数
HEALTH_PATH = "/healthz"

_owner_var: contextvars.ContextVar[str] = contextvars.ContextVar("smart3w_owner", default=OWNER_LOCAL)


def token_owner(token: str) -> str:
    """把 token 映射为不可逆的 owner id（不回显 token 本身）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def current_owner() -> str:
    """当前调用者 owner；stdio/本地无鉴权模式返回 `local`。"""
    return _owner_var.get() or OWNER_LOCAL


def set_owner(owner: str) -> contextvars.Token[str]:
    return _owner_var.set(owner)


def reset_owner(token: contextvars.Token[str]) -> None:
    _owner_var.reset(token)


def is_loopback_host(host: str) -> bool:
    value = (host or "").strip().lower()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return value in {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}


def allow_insecure_enabled(environ: dict[str, str] | None = None) -> bool:
    """是否显式允许无鉴权 HTTP 运行（仅限本机开发/测试）。默认关闭。"""
    env = os.environ if environ is None else environ
    raw = (env.get("SMART3W_ALLOW_INSECURE") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


ADMIN_TOKEN_ENV = "SMART3W_ADMIN_TOKEN"
ADMIN_TOKENS_ENV = "SMART3W_ADMIN_TOKENS"


def _read_token_values(env: Mapping[str, str], single_key: str, multi_key: str) -> list[str]:
    """读取单个 + 逗号分隔 token 环境变量；空值忽略，保序去重。"""
    raw: list[str] = []
    single = (env.get(single_key) or "").strip()
    if single:
        raw.append(single)
    multi = env.get(multi_key) or ""
    for item in multi.split(","):
        value = item.strip()
        if value:
            raw.append(value)
    tokens: list[str] = []
    for token in raw:
        if token not in tokens:
            tokens.append(token)
    return tokens


def read_admin_tokens(environ: Mapping[str, str] | None = None) -> list[str]:
    """读取显式配置的 WebUI 管理员 token（SMART3W_ADMIN_TOKEN(S)）。"""
    env = os.environ if environ is None else environ
    return _read_token_values(env, ADMIN_TOKEN_ENV, ADMIN_TOKENS_ENV)


def read_auth_tokens(environ: Mapping[str, str] | None = None) -> list[str]:
    """从环境变量读取 token 列表（含管理员 token）；空值忽略，保序去重。"""
    env = os.environ if environ is None else environ
    raw = _read_token_values(env, "SMART3W_AUTH_TOKEN", "SMART3W_AUTH_TOKENS")
    raw.extend(read_admin_tokens(env))
    tokens: list[str] = []
    for token in raw:
        if token not in tokens:
            tokens.append(token)
    return tokens


def resolve_admin_tokens(tokens: Iterable[str], environ: Mapping[str, str] | None = None) -> list[str]:
    """决定哪些已配置 token 拥有 WebUI 管理员权限。

    优先级：显式 SMART3W_ADMIN_TOKEN(S) → 单个 SMART3W_AUTH_TOKEN（兼容旧单 token
    部署）→ 仅一个 token 时自动为管理员。多 token 且未配置管理员 token 时默认
    没有管理员（fail-closed，控制台只读），升级后需显式配置管理员 token。
    """
    env = os.environ if environ is None else environ
    known = list(tokens)
    configured = read_admin_tokens(env)
    if configured:
        return [token for token in configured if token in known]
    single = (env.get("SMART3W_AUTH_TOKEN") or "").strip()
    if single and single in known:
        return [single]
    if len(known) == 1:
        return [known[0]]
    return []


def validate_tokens(tokens: Iterable[str]) -> None:
    for token in tokens:
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"SMART3W_AUTH_TOKEN(S) 中有一个 token 长度不足 {MIN_TOKEN_LENGTH} 个字符；"
                '请使用足够长的随机串（例如 `python -c "import secrets;print(secrets.token_urlsafe(32))"`）'
            )


class TokenRegistry:
    """静态 token 表；比较使用常量时间，避免时序侧信道。"""

    def __init__(self, tokens: Iterable[str], admin_tokens: Iterable[str] | None = None):
        self._owners: dict[str, str] = {}
        for token in tokens:
            self._owners[token] = token_owner(token)
        if admin_tokens is None:
            # 单 token 部署保持兼容；多 token 且未显式指定管理员时默认无管理员。
            admin_tokens = list(self._owners) if len(self._owners) == 1 else []
        self._admin_owners: frozenset[str] = frozenset(
            self._owners[token] for token in admin_tokens if token in self._owners
        )

    def __len__(self) -> int:
        return len(self._owners)

    def is_admin_owner(self, owner: str | None) -> bool:
        return bool(owner) and owner in self._admin_owners

    def is_admin_token(self, token: str) -> bool:
        owner = self.owner_for(token)
        return self.is_admin_owner(owner)

    def owner_for(self, token: str) -> str | None:
        if not token:
            return None
        candidate = None
        for known, owner in self._owners.items():
            if hmac.compare_digest(known, token):
                candidate = owner
        return candidate


class AuthRateLimiter:
    """按 owner 的滑动窗口限流；线程安全，只在 HTTP 中间件里调用。"""

    def __init__(self, limit_per_minute: int = DEFAULT_RATE_LIMIT, window: float = 60.0):
        self.limit = max(1, limit_per_minute)
        self.window = window
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, owner: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            events = self._events.setdefault(owner, deque())
            while events and events[0] < cutoff:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


def _json_body(payload: dict[str, object]) -> tuple[bytes, list[tuple[bytes, bytes]]]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
    ]
    return body, headers


class BearerAuthMiddleware:
    """校验 `Authorization: Bearer <token>`，并把 owner 写入 contextvar。

    `/healthz` 不要求鉴权且只返回服务存活信息；显式配置的 `public_redirects`
    仅对 GET/HEAD 返回 307；其余路径一律 401/429。
    非 HTTP scope（lifespan）直接透传。
    """

    def __init__(
        self,
        app,
        registry: TokenRegistry,
        limiter: AuthRateLimiter | None = None,
        health_path: str = HEALTH_PATH,
        version: str = "",
        allow_insecure: bool = False,
        delegate_prefixes: Iterable[str] = (),
        public_redirects: Mapping[str, str] | None = None,
    ):
        self.app = app
        self.registry = registry
        self.limiter = limiter
        self.health_path = health_path
        self.version = version
        self.allow_insecure = bool(allow_insecure)
        # 仅用于交给自带完整鉴权的子系统（如 /ui WebUI）；默认空，不改变原有 fail-closed 行为。
        self.delegate_prefixes = tuple(
            str(prefix).strip() for prefix in delegate_prefixes if str(prefix).strip().startswith("/")
        )
        # 显式公开的站内跳转（仅 GET/HEAD，精确匹配路径）；默认空，不改变鉴权边界。
        self.public_redirects: dict[str, str] = {}
        for source, target in (public_redirects or {}).items():
            src = str(source).strip()
            dst = str(target).strip()
            if (
                not src.startswith("/")
                or src.startswith("//")
                or not dst.startswith("/")
                or dst.startswith("//")
                or any(ch in src + dst for ch in "\r\n")
            ):
                raise ValueError("public_redirects 必须是站内路径到站内路径的映射")
            self.public_redirects[src] = dst

    def _is_delegated(self, path: str) -> bool:
        for prefix in self.delegate_prefixes:
            base = prefix.rstrip("/") or "/"
            if base == "/" or path == base or path.startswith(base + "/"):
                return True
        return False

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or "/"
        if path.rstrip("/") == self.health_path:
            body, headers = _json_body({"status": "ok", "version": self.version})
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return
        redirect_target = self.public_redirects.get(path)
        if redirect_target is not None and str(scope.get("method") or "").upper() in ("GET", "HEAD"):
            headers = [
                (b"location", redirect_target.encode("latin-1")),
                (b"cache-control", b"no-store"),
                (b"content-length", b"0"),
            ]
            await send({"type": "http.response.start", "status": 307, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return
        if self._is_delegated(path):
            await self.app(scope, receive, send)
            return

        token = ""
        for name, value in scope.get("headers") or []:
            if name.lower() == b"authorization":
                raw = value.decode("latin-1").strip()
                if raw.lower().startswith("bearer "):
                    token = raw[7:].strip()
                break
        # Fail-closed：token 表为空时绝不匿名放行，除非启动时显式开启了
        # SMART3W_ALLOW_INSECURE（仅本机开发逃生阀）。即使命中逃生阀，
        # 也照常走下面的限流与 owner 上下文，不再绕过限流器。
        owner: str | None
        if not len(self.registry):
            if not self.allow_insecure:
                body, headers = _json_body(
                    {
                        "error": "unauthorized",
                        "error_code": "AUTH_REQUIRED",
                        "message": "服务未配置鉴权 token（SMART3W_AUTH_TOKEN）；已拒绝未鉴权请求",
                    },
                )
                headers.append((b"www-authenticate", b'Bearer realm="smart3w"'))
                await send({"type": "http.response.start", "status": 401, "headers": headers})
                await send({"type": "http.response.body", "body": body})
                return
            owner = OWNER_LOCAL
        else:
            owner = self.registry.owner_for(token)
        if owner is None:
            body, headers = _json_body(
                {
                    "error": "unauthorized",
                    "error_code": "AUTH_REQUIRED",
                    "message": "需要 Bearer token（SMART3W_AUTH_TOKEN）",
                },
            )
            headers.append((b"www-authenticate", b'Bearer realm="smart3w"'))
            await send({"type": "http.response.start", "status": 401, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return
        if self.limiter is not None and not self.limiter.allow(owner):
            body, headers = _json_body(
                {"error": "rate_limited", "error_code": "RATE_LIMITED", "message": "请求过于频繁，请稍后重试"},
            )
            headers.append((b"retry-after", b"60"))
            await send({"type": "http.response.start", "status": 429, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return

        ctx = _owner_var.set(owner)
        # MCP Streamable HTTP 用 scope["user"] 识别会话归属：未设置时
        # requestor 恒为 None，会让不同 token 复用同一 Mcp-Session-Id。
        # 这里只放不可逆 owner 标识，不把原始 token 写入 scope 或日志。
        had_user = "user" in scope
        previous_user = scope.get("user")
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
        from mcp.server.auth.provider import AccessToken

        scope["user"] = AuthenticatedUser(AccessToken(token=owner, client_id=owner, scopes=[]))
        try:
            await self.app(scope, receive, send)
        finally:
            if had_user:
                scope["user"] = previous_user
            else:
                scope.pop("user", None)
            _owner_var.reset(ctx)
