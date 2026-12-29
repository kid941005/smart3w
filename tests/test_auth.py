"""鉴权与限流测试：token 解析、owner 映射、绑定校验与 ASGI 中间件。"""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_auth as auth  # noqa: E402

GOOD_TOKEN = "unit-token-alpha-000111"


async def _ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


def _client(app, **kwargs):
    from starlette.testclient import TestClient

    return TestClient(app, **kwargs)


def test_token_owner_is_stable_sha256_prefix():
    expected = hashlib.sha256(GOOD_TOKEN.encode()).hexdigest()[:12]
    assert auth.token_owner(GOOD_TOKEN) == expected
    assert len(auth.token_owner("unit-token-beta-222333")) == 12
    assert auth.token_owner(GOOD_TOKEN) != auth.token_owner("unit-token-beta-222333")


def test_current_owner_defaults_to_local_and_roundtrips():
    assert auth.current_owner() == auth.OWNER_LOCAL
    token = auth.set_owner("abcdef123456")
    try:
        assert auth.current_owner() == "abcdef123456"
    finally:
        auth.reset_owner(token)
    assert auth.current_owner() == auth.OWNER_LOCAL


def test_read_auth_tokens_merges_and_dedupes():
    env = {"SMART3W_AUTH_TOKEN": GOOD_TOKEN, "SMART3W_AUTH_TOKENS": GOOD_TOKEN + ", unit-token-gamma-444555 ,"}
    assert auth.read_auth_tokens(env) == [GOOD_TOKEN, "unit-token-gamma-444555"]
    assert auth.read_auth_tokens({}) == []


def test_read_auth_tokens_merges_explicit_admin_tokens():
    admin = "a" * 32
    viewer = "b" * 32
    env = {
        "SMART3W_AUTH_TOKENS": viewer,
        "SMART3W_ADMIN_TOKEN": admin,
        "SMART3W_ADMIN_TOKENS": admin + "," + viewer,
    }
    assert auth.read_admin_tokens(env) == [admin, viewer]
    assert auth.read_auth_tokens(env) == [viewer, admin]


def test_resolve_admin_tokens_priority_and_fail_closed():
    admin = "a" * 32
    viewer = "b" * 32
    other = "c" * 32
    # 多 token 未配置管理员：默认无管理员（只读）。
    assert auth.resolve_admin_tokens([admin, viewer], {}) == []
    # 显式管理员优先，即使配置了 SMART3W_AUTH_TOKEN。
    env = {"SMART3W_ADMIN_TOKENS": admin, "SMART3W_AUTH_TOKEN": viewer}
    assert auth.resolve_admin_tokens([admin, viewer], env) == [admin]
    # 显式管理员 token 不在已认证列表时不生效。
    assert auth.resolve_admin_tokens([viewer], {"SMART3W_ADMIN_TOKEN": other}) == []
    # 旧单 SMART3W_AUTH_TOKEN 兼容为管理员。
    assert auth.resolve_admin_tokens([admin, viewer], {"SMART3W_AUTH_TOKEN": admin}) == [admin]
    # 仅一个 token（即使来自列表）自动为管理员。
    assert auth.resolve_admin_tokens([viewer], {}) == [viewer]


def test_token_registry_admin_role_is_explicit_and_defaults_to_single_token():
    admin = "a" * 32
    viewer = "b" * 32
    single = auth.TokenRegistry([viewer])
    assert single.is_admin_token(viewer) and not single.is_admin_token(admin)
    multi = auth.TokenRegistry([viewer, admin])
    assert not multi.is_admin_token(viewer) and not multi.is_admin_token(admin)
    explicit = auth.TokenRegistry([viewer, admin], admin_tokens=[admin])
    assert explicit.is_admin_token(admin) and not explicit.is_admin_token(viewer)
    assert not explicit.is_admin_token("")


def test_validate_tokens_rejects_short_token():
    auth.validate_tokens([])
    auth.validate_tokens([GOOD_TOKEN])
    with pytest.raises(ValueError):
        auth.validate_tokens(["short"])


def test_is_loopback_host_detection():
    assert auth.is_loopback_host("127.0.0.1") is True
    assert auth.is_loopback_host("localhost") is True
    assert auth.is_loopback_host("0.0.0.0") is False
    assert auth.is_loopback_host("192.168.1.2") is False


def test_allow_insecure_enabled_parses_only_explicit_truthy_values():
    assert auth.allow_insecure_enabled({}) is False
    assert auth.allow_insecure_enabled({"SMART3W_ALLOW_INSECURE": "0"}) is False
    assert auth.allow_insecure_enabled({"SMART3W_ALLOW_INSECURE": ""}) is False
    for raw in ("1", "true", "YES", " on "):
        assert auth.allow_insecure_enabled({"SMART3W_ALLOW_INSECURE": raw}) is True


def test_middleware_without_tokens_rejects_anonymous_requests_even_on_loopback():
    seen = {}

    async def app(scope, receive, send):
        seen["called"] = True
        await _ok_app(scope, receive, send)

    wrapped = auth.BearerAuthMiddleware(
        app, auth.TokenRegistry([]), auth.AuthRateLimiter(limit_per_minute=1), version="1.2.3"
    )
    client = _client(wrapped)
    for path in ("/mcp", "/mcp/custom"):
        resp = client.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert resp.status_code == 401
        assert resp.json()["error_code"] == "AUTH_REQUIRED"
        assert "www-authenticate" in resp.headers
    # 即使带任意 Authorization，空 registry 也绝不匿名放行，且不进入内层 MCP 应用。
    resp = client.get("/mcp", headers={"Authorization": "Bearer " + GOOD_TOKEN})
    assert resp.status_code == 401
    assert "called" not in seen
    assert client.get("/healthz").json() == {"status": "ok", "version": "1.2.3"}


def test_middleware_allow_insecure_empty_registry_still_rate_limited():
    seen = {}

    async def app(scope, receive, send):
        seen["owner"] = auth.current_owner()
        seen["calls"] = seen.get("calls", 0) + 1
        await _ok_app(scope, receive, send)

    wrapped = auth.BearerAuthMiddleware(
        app,
        auth.TokenRegistry([]),
        auth.AuthRateLimiter(limit_per_minute=1),
        version="1.2.3",
        allow_insecure=True,
    )
    client = _client(wrapped)
    assert client.get("/mcp").status_code == 200
    assert seen == {"owner": auth.OWNER_LOCAL, "calls": 1}
    # 显式逃生阀只放行匿名请求，不得绕过限流；/healthz 仍免鉴权且不计入限流。
    assert client.get("/mcp").status_code == 429
    assert client.get("/healthz").json() == {"status": "ok", "version": "1.2.3"}
    assert seen["calls"] == 1


def test_middleware_public_redirects_are_opt_in_exact_and_get_head_only():
    seen = {"calls": 0}

    async def app(scope, receive, send):
        seen["calls"] += 1
        await _ok_app(scope, receive, send)

    wrapped = auth.BearerAuthMiddleware(
        app,
        auth.TokenRegistry([]),
        auth.AuthRateLimiter(limit_per_minute=100),
        version="1.2.3",
        public_redirects={"/": "/ui"},
    )
    client = _client(wrapped)
    for method in ("GET", "HEAD"):
        response = client.request(method, "/", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/ui"
        assert response.headers["cache-control"] == "no-store"
        assert response.content == b""
    assert client.post("/").status_code == 401
    assert client.get("/ui").status_code == 401
    assert client.get("/ui-other").status_code == 401
    assert client.get("/healthz").status_code == 200
    assert seen["calls"] == 0
    with pytest.raises(ValueError):
        auth.BearerAuthMiddleware(app, auth.TokenRegistry([]), public_redirects={"/": "//evil.example"})


def _mcp_initialize_body(request_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1"},
        },
    }


def test_real_mcp_asgi_without_tokens_rejects_initialize_list_and_call():
    import mcp_server

    inner = mcp_server.mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    wrapped = auth.BearerAuthMiddleware(
        inner,
        auth.TokenRegistry([]),
        auth.AuthRateLimiter(limit_per_minute=600),
        version=mcp_server.__version__,
    )
    headers = {"Accept": "application/json, text/event-stream"}
    requests = [
        _mcp_initialize_body(),
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "smart3w_doctor", "arguments": {}}},
    ]
    with _client(wrapped, base_url="http://127.0.0.1:50826") as client:
        for body in requests:
            resp = client.post("/mcp", json=body, headers=headers)
            assert resp.status_code == 401, body["method"]
            assert resp.json()["error_code"] == "AUTH_REQUIRED"
        assert client.get("/healthz").status_code == 200


def test_real_mcp_asgi_authenticated_handshake_and_unauth_tool_calls():
    import mcp_server

    inner = mcp_server.mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    wrapped = auth.BearerAuthMiddleware(
        inner,
        auth.TokenRegistry([GOOD_TOKEN]),
        auth.AuthRateLimiter(limit_per_minute=600),
        version=mcp_server.__version__,
    )
    base_headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer " + GOOD_TOKEN,
    }
    with _client(wrapped, base_url="http://127.0.0.1:50826") as client:
        init = client.post("/mcp", json=_mcp_initialize_body(), headers=base_headers)
        assert init.status_code == 200
        session_id = init.headers["mcp-session-id"]
        session_headers = dict(base_headers)
        session_headers["mcp-session-id"] = session_id
        session_headers["mcp-protocol-version"] = "2025-03-26"
        initialized = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=session_headers,
        )
        assert initialized.status_code == 202
        listed = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers=session_headers,
        )
        assert listed.status_code == 200
        assert "smart3w_fetch" in listed.text
        # 同一会话去掉/伪造 Authorization 后，tools/list 与 tools/call 都必须 401。
        no_auth = {k: v for k, v in session_headers.items() if k != "Authorization"}
        bad_auth = dict(no_auth, Authorization="Bearer " + "x" * 32)
        for headers in (no_auth, bad_auth):
            for body in (
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "smart3w_doctor", "arguments": {}},
                },
            ):
                resp = client.post("/mcp", json=body, headers=headers)
                assert resp.status_code == 401
                assert resp.json()["error_code"] == "AUTH_REQUIRED"


def test_real_mcp_asgi_session_is_bound_to_authenticated_owner():
    import mcp_server

    other_token = "unit-token-b-0123456789abcdef"
    inner = mcp_server.mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    wrapped = auth.BearerAuthMiddleware(
        inner,
        auth.TokenRegistry([GOOD_TOKEN, other_token]),
        auth.AuthRateLimiter(limit_per_minute=600),
        version=mcp_server.__version__,
    )
    headers_a = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer " + GOOD_TOKEN,
    }
    headers_b = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer " + other_token,
    }
    with _client(wrapped, base_url="http://127.0.0.1:50826") as client:
        init_a = client.post("/mcp", json=_mcp_initialize_body(), headers=headers_a)
        assert init_a.status_code == 200
        session_a = init_a.headers["mcp-session-id"]
        session_a_headers = dict(
            headers_a,
            **{
                "mcp-session-id": session_a,
                "mcp-protocol-version": "2025-03-26",
            },
        )
        initialized_a = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=session_a_headers,
        )
        assert initialized_a.status_code == 202

        # token B 不能复用 token A 创建的 Mcp-Session-Id。
        hijack = dict(
            headers_b,
            **{
                "mcp-session-id": session_a,
                "mcp-protocol-version": "2025-03-26",
            },
        )
        stolen = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=hijack)
        assert stolen.status_code == 404
        assert "smart3w_fetch" not in stolen.text

        # token A 仍可正常使用自己的会话。
        listed_a = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, headers=session_a_headers
        )
        assert listed_a.status_code == 200
        assert "smart3w_fetch" in listed_a.text

        # token B 新建自己的会话可行，且会话 id 与 A 不同。
        init_b = client.post("/mcp", json=_mcp_initialize_body(), headers=headers_b)
        assert init_b.status_code == 200
        session_b = init_b.headers["mcp-session-id"]
        assert session_b != session_a

        # 只带 B 自己的会话可用，仍不能劫持 A 的会话。
        session_b_headers = dict(
            headers_b,
            **{
                "mcp-session-id": session_b,
                "mcp-protocol-version": "2025-03-26",
            },
        )
        listed_b = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, headers=session_b_headers
        )
        assert listed_b.status_code == 200
        stolen_again = client.post("/mcp", json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, headers=hijack)
        assert stolen_again.status_code == 404


def test_auth_middleware_sets_mcp_user_and_restores_scope():
    import asyncio

    sentinel = object()
    seen = {}
    unauthorized_seen = []

    async def app(scope, receive, send):
        if scope["path"] == "/mcp":
            seen["user"] = scope.get("user")
            seen["owner"] = auth.current_owner()
        else:
            unauthorized_seen.append(scope.get("user"))
        await _ok_app(scope, receive, send)

    wrapped = auth.BearerAuthMiddleware(app, auth.TokenRegistry([GOOD_TOKEN]))

    async def call(path: str, headers):
        scope = {"type": "http", "path": path, "method": "GET", "headers": headers, "user": sentinel}
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await wrapped(scope, receive, send)
        return scope, sent

    async def run():
        auth_headers = [(b"authorization", ("Bearer " + GOOD_TOKEN).encode("latin-1"))]
        scope_auth, sent_auth = await call("/mcp", auth_headers)
        assert sent_auth[0]["status"] == 200
        assert scope_auth["user"] is sentinel
        assert auth.current_owner() == auth.OWNER_LOCAL

        # 未认证请求保持 401 且不向下游传入 user。
        scope_unauth, sent_unauth = await call("/mcp", [])
        assert sent_unauth[0]["status"] == 401
        assert scope_unauth["user"] is sentinel
        assert unauthorized_seen == []

        # /healthz 直接返回，不受鉴权上下文影响。
        scope_health, sent_health = await call("/healthz", [])
        assert sent_health[0]["status"] == 200
        assert scope_health["user"] is sentinel

        # 原有 user 为 None 时，finally 后应将新增的 user 键移除。
        scope_none = {"type": "http", "path": "/mcp", "method": "GET", "headers": auth_headers}
        sent_none = []

        async def receive_none():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send_none(message):
            sent_none.append(message)

        await wrapped(scope_none, receive_none, send_none)
        assert "user" not in scope_none

    asyncio.run(run())

    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    assert isinstance(seen["user"], AuthenticatedUser)
    assert seen["user"].access_token.client_id == auth.token_owner(GOOD_TOKEN)
    assert seen["user"].access_token.token == auth.token_owner(GOOD_TOKEN)
    assert seen["user"].access_token.token != GOOD_TOKEN
    assert seen["user"].scopes == []
    assert seen["owner"] == auth.token_owner(GOOD_TOKEN)
    assert GOOD_TOKEN not in repr(seen["user"].access_token)


def test_token_registry_maps_owner_and_rejects_unknown():
    registry = auth.TokenRegistry([GOOD_TOKEN, "unit-token-gamma-444555"])
    assert len(registry) == 2
    assert registry.owner_for(GOOD_TOKEN) == auth.token_owner(GOOD_TOKEN)
    assert registry.owner_for("unit-token-none-000000") is None


def test_rate_limiter_blocks_after_limit(monkeypatch):
    limiter = auth.AuthRateLimiter(limit_per_minute=2, window=60)
    assert limiter.allow("o") is True
    assert limiter.allow("o") is True
    assert limiter.allow("o") is False
    assert limiter.allow("other") is True
    limiter.reset()
    assert limiter.allow("o") is True


def test_middleware_requires_bearer_token_and_sets_owner():
    seen = {}
    auth._owner_var.set(None)

    async def app(scope, receive, send):
        seen["owner"] = auth.current_owner()
        await _ok_app(scope, receive, send)

    wrapped = auth.BearerAuthMiddleware(app, auth.TokenRegistry([GOOD_TOKEN]), version="1.2.3")
    client = _client(wrapped)
    assert client.get("/mcp").status_code == 401
    assert client.get("/mcp", headers={"Authorization": "Bearer bad-token-000000"}).status_code == 401
    assert client.get("/healthz").json() == {"status": "ok", "version": "1.2.3"}
    resp = client.get("/mcp", headers={"authorization": "Bearer " + GOOD_TOKEN})
    assert resp.status_code == 200
    assert seen["owner"] == auth.token_owner(GOOD_TOKEN)
    assert auth.current_owner() == auth.OWNER_LOCAL


def test_middleware_rate_limits_per_owner():
    wrapped = auth.BearerAuthMiddleware(
        _ok_app, auth.TokenRegistry([GOOD_TOKEN]), auth.AuthRateLimiter(limit_per_minute=1)
    )
    client = _client(wrapped)
    headers = {"Authorization": "Bearer " + GOOD_TOKEN}
    assert client.get("/mcp", headers=headers).status_code == 200
    resp = client.get("/mcp", headers=headers)
    assert resp.status_code == 429
    assert "retry-after" in resp.headers
