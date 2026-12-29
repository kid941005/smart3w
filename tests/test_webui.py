"""Smart3W 管理台（/ui）回归测试：认证、CSRF、会话、排序/免费策略、密钥与连通性测试。"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import smart3w_quota_ledger as quota_ledger
import smart3w_webui as ui
from smart3w_auth import AuthRateLimiter, BearerAuthMiddleware, TokenRegistry, resolve_admin_tokens, token_owner
from smart3w_search_providers import PROVIDERS, anonymous_fingerprint, key_fingerprint
from smart3w_version import __version__

TOKEN = "local-unit-token-aaaaaaaaaaaaaaaa"
TOKEN_SECOND = "local-unit-token-bbbbbbbbbbbbbbbb"
WRONG_TOKEN = "local-unit-token-cccccccccccccccc"
CSRF = {"X-Smart3W-UI": "1"}
COOKIE_NAME = ui.WebUISessionStore.COOKIE_NAME
DEFAULT_ORDER = ["searxng", "deepseek", "tavily", "brave", "exa", "firecrawl", "yuanbao", "doubao", "anysearch"]


def _cookie_from(response) -> str:
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(COOKIE_NAME + "="):
            return header.split(";", 1)[0].split("=", 1)[1]
    return ""


def _login(client, token: str = TOKEN, headers=CSRF):
    return client.post("/ui/api/login", json={"token": token}, headers=headers)


def _logged_in(make_ui, **kwargs):
    env = make_ui(**kwargs)
    response = _login(env.client)
    assert response.status_code == 200, response.text
    return env


def _provider(state: dict, name: str) -> dict:
    return next(item for item in state["providers"] if item["name"] == name)


@pytest.fixture
def ui_env(tmp_path, monkeypatch):
    for provider in PROVIDERS.values():
        for var in (*getattr(provider, "key_envs", ()), *getattr(provider, "multi_key_envs", ())):
            monkeypatch.delenv(var, raising=False)
    for var in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
        "SEARXNG_INSTANCE",
        "SMART3W_UI_SESSION_TTL",
        "SMART3W_UI_MAX_SESSIONS",
        "SMART3W_UI_LOGIN_RATE_LIMIT",
        "SMART3W_ADMIN_TOKEN",
        "SMART3W_ADMIN_TOKENS",
    ):
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "state" / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    return path


@pytest.fixture
def make_ui(ui_env, monkeypatch):
    clients = []

    def factory(*, tokens=(TOKEN,), allow_insecure=False, login_rate=1000, rate_limit=1000, ttl=3600, max_sessions=32):
        monkeypatch.setenv("SMART3W_UI_SESSION_TTL", str(ttl))
        monkeypatch.setenv("SMART3W_UI_MAX_SESSIONS", str(max_sessions))
        monkeypatch.setenv("SMART3W_UI_LOGIN_RATE_LIMIT", str(login_rate))
        token_list = list(tokens)
        registry = TokenRegistry(token_list, admin_tokens=resolve_admin_tokens(token_list))
        limiter = AuthRateLimiter(rate_limit)

        async def _protected(request):
            return JSONResponse({"ok": True})

        app = Starlette(
            routes=[
                Route("/mcp", _protected, methods=["GET", "POST"]),
                Route("/other", _protected, methods=["GET"]),
            ]
        )
        ui_app = ui.attach_webui(
            app, registry=registry, limiter=limiter, allow_insecure=allow_insecure, version=__version__
        )
        outer = BearerAuthMiddleware(
            app,
            registry,
            limiter,
            version=__version__,
            allow_insecure=allow_insecure,
            delegate_prefixes=("/ui",),
            public_redirects={"/": "/ui"},
        )
        client = TestClient(outer, base_url="http://testserver.local")
        clients.append(client)
        return SimpleNamespace(
            client=client,
            app=app,
            ui_app=ui_app,
            outer=outer,
            registry=registry,
            limiter=limiter,
            sessions=ui_app.state.webui_sessions,
        )

    yield factory
    for client in clients:
        client.close()


# ---------- 页面与响应头 ----------


def test_page_public_has_per_request_nonce_and_hardened_headers(make_ui):
    client = make_ui().client
    first = client.get("/ui/")
    assert first.status_code == 200
    assert first.headers["content-type"].startswith("text/html")
    csp = first.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "unsafe-inline" not in csp
    nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
    assert len(nonce) >= 16
    assert f"script-src 'nonce-{nonce}'" in csp and f"style-src 'nonce-{nonce}'" in csp
    assert f'<script nonce="{nonce}">' in first.text
    assert "__CSP_NONCE__" not in first.text
    assert "__SMART3W_VERSION__" not in first.text
    assert "<!--SCRIPT_PLACEHOLDER-->" not in first.text
    assert 'id="version-pill"' in first.text
    assert first.headers["x-content-type-options"] == "nosniff"
    assert first.headers["referrer-policy"] == "no-referrer"
    assert first.headers["x-frame-options"] == "DENY"
    assert first.headers["cache-control"] == "no-store"
    second = client.get("/ui/")
    second_nonce = re.search(r"script-src 'nonce-([^']+)'", second.headers["content-security-policy"]).group(1)
    assert second_nonce != nonce
    assert client.head("/ui/").status_code == 200


def test_page_does_not_embed_keys_or_config_path(make_ui, monkeypatch, ui_env):
    secret = "exa-secret-value"
    monkeypatch.setenv("EXA_API_KEY", secret)
    response = make_ui().client.get("/ui/")
    assert response.status_code == 200
    assert secret not in response.text
    assert str(ui_env) not in response.text
    assert "exa-secret-value" not in response.text


def test_ui_without_trailing_slash_serves_login_page_directly(make_ui):
    client = make_ui().client
    response = client.get("/ui", follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "location" not in response.headers
    assert 'id="login-view"' in response.text
    assert 'id="login-form"' in response.text
    assert 'id="app-view"' in response.text
    assert client.head("/ui").status_code == 200
    # 页面公开，但未登录时数据接口仍必须拒绝，由前端显示登录视图。
    assert client.get("/ui/api/state").status_code == 401


def test_root_redirects_to_ui_without_weakening_api_auth(make_ui):
    client = make_ui().client
    for method in ("GET", "HEAD"):
        response = client.request(method, "/", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/ui"
        assert response.headers["cache-control"] == "no-store"
        assert response.content == b""
    assert client.get("/ui").status_code == 200
    # 跳转只公开根路径的 GET/HEAD；其他方法与受保护接口仍走鉴权。
    assert client.post("/", follow_redirects=False).status_code == 401
    for path in ("/mcp", "/ui-other", "/ui/api/state"):
        assert client.get(path).status_code == 401


# ---------- 认证边界与 CSRF ----------


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/mcp"),
        ("POST", "/mcp"),
        ("GET", "/other"),
        ("GET", "/ui-other"),
        ("GET", "/ui/api/state"),
        ("GET", "/ui/api/state/"),
        ("POST", "/ui/api/order"),
        ("POST", "/ui/api/logout"),
        ("POST", "/ui/api/searxng-instance"),
        ("DELETE", "/ui/api/providers/exa/keys/0123456789abcdef"),
    ],
)
def test_unauthenticated_requests_rejected(make_ui, method, path):
    response = make_ui().client.request(method, path)
    assert response.status_code == 401
    assert response.json()["error_code"] == ("AUTH_REQUIRED" if not path.startswith("/ui/") else "UI_AUTH_REQUIRED")
    if not path.startswith("/ui/"):
        assert "bearer" in response.headers["www-authenticate"].lower()


def test_outer_bearer_does_not_read_ui_cookie_and_ui_accepts_bearer(make_ui):
    env = _logged_in(make_ui)
    client = env.client
    assert client.get("/ui/api/state").status_code == 200
    # 管理台会话 Cookie 不能访问 /mcp；MCP Bearer 也不能被错误用于其他路径。
    assert client.get("/mcp").status_code == 401
    assert client.get("/ui-other").status_code == 401
    assert client.get("/healthz").status_code == 200
    assert _cookie_from(_login(client)) not in client.get("/ui/api/state").text
    # 无 Cookie 时，Bearer 可以直接访问管理 API。
    bare = make_ui(tokens=(TOKEN,)).client
    response = bare.get("/ui/api/state", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200 and response.json()["version"] == __version__
    # Authorization 头存在时优先于 Cookie；错误的 Bearer 不会回落到 Cookie 会话。
    wrong = client.get("/ui/api/state", headers={"Authorization": "Bearer " + WRONG_TOKEN})
    assert wrong.status_code == 401 and wrong.json()["error_code"] == "UI_AUTH_REQUIRED"
    # 同一 Cookie 请求去 /mcp 依旧被外层 Bearer 拦截。
    mcp = client.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert mcp.status_code == 200 and mcp.json() == {"ok": True}


def test_write_requests_require_csrf_header_for_cookie_and_bearer(make_ui):
    env = _logged_in(make_ui)
    client = env.client
    order_body = {
        "order": ["exa", "searxng", "deepseek", "tavily", "brave", "firecrawl", "yuanbao", "doubao", "anysearch"]
    }
    for headers in ({}, {"X-Smart3W-UI": "0"}, {"X-Smart3W-UI": ""}, {"Origin": "https://evil.example"}):
        response = client.post("/ui/api/order", json=order_body, headers=headers)
        assert response.status_code == 403, response.text
        assert response.json()["error_code"] == "CSRF_REQUIRED"
    assert client.get("/ui/api/state").json()["order"] == DEFAULT_ORDER
    response = client.post("/ui/api/order", json=order_body, headers={"x-smart3w-ui": "1"})
    assert response.status_code == 200 and response.json()["state"]["order"] == order_body["order"]
    # Bearer 调用写入同样需要 CSRF 头。
    bare = make_ui(tokens=(TOKEN,)).client
    auth = {"Authorization": f"Bearer {TOKEN}"}
    missing = bare.post("/ui/api/default-provider", json={"value": "free"}, headers=auth)
    assert missing.status_code == 403 and missing.json()["error_code"] == "CSRF_REQUIRED"
    ok = bare.post("/ui/api/default-provider", json={"value": "free"}, headers={**auth, **CSRF})
    assert ok.status_code == 200 and ok.json()["state"]["strategy"]["mode"] == "free"
    # 未登录的写请求即使携带 CSRF 头仍然 401。
    assert make_ui().client.post("/ui/api/order", json=order_body, headers=CSRF).status_code == 401


def test_login_validates_header_body_and_returns_hardened_cookie(make_ui):
    env = make_ui(ttl=1800)
    client = env.client
    no_header = _login(client, headers={})
    assert no_header.status_code == 403 and no_header.json()["error_code"] == "CSRF_REQUIRED"
    good = _login(client)
    assert good.status_code == 200 and good.json() == {"success": True}
    cookie_headers = good.headers.get_list("set-cookie")
    header = next(item for item in cookie_headers if item.startswith(COOKIE_NAME + "="))
    lowered = header.lower()
    assert "httponly" in lowered and "samesite=strict" in lowered
    assert "path=/ui" in lowered and "max-age=1800" in lowered
    assert "secure" not in lowered
    raw_cookie = _cookie_from(good)
    assert len(raw_cookie) >= 32
    assert TOKEN not in raw_cookie and TOKEN not in header.split(";", 1)[0].split("=", 1)[1]
    assert good.headers["cache-control"] == "no-store"
    assert client.get("/ui/api/state").status_code == 200
    state = client.get("/ui/api/state")
    assert state.headers["cache-control"] == "no-store"
    # 错误/空 token
    for bad in (WRONG_TOKEN, TOKEN + "x"):
        response = _login(client, token=bad)
        assert response.status_code == 401 and response.json()["error_code"] == "INVALID_TOKEN"
    assert "set-cookie" not in response.headers
    for payload in ({"token": ""}, {"token": "   "}, {}, {"token": 123}):
        response = client.post("/ui/api/login", json=payload, headers=CSRF)
        assert response.status_code == 400 and response.json()["error_code"] == "INVALID_REQUEST"
    # 媒体类型与 JSON 校验
    response = client.post("/ui/api/login", content="token=x", headers={**CSRF, "Content-Type": "text/plain"})
    assert response.status_code == 415 and response.json()["error_code"] == "UNSUPPORTED_MEDIA_TYPE"
    response = client.post("/ui/api/login", content=b"{broken", headers={**CSRF, "Content-Type": "application/json"})
    assert response.status_code == 400 and response.json()["error_code"] == "INVALID_JSON"
    response = client.post("/ui/api/login", content=b"[1, 2]", headers={**CSRF, "Content-Type": "application/json"})
    assert response.status_code == 400 and response.json()["error_code"] == "INVALID_REQUEST"
    big = json.dumps({"token": "x" * 9000}).encode("utf-8")
    response = client.post("/ui/api/login", content=big, headers={**CSRF, "Content-Type": "application/json"})
    assert response.status_code == 413 and response.json()["error_code"] == "PAYLOAD_TOO_LARGE"


def test_login_cookie_secure_behind_https_proxy(make_ui):
    client = make_ui().client
    response = client.post("/ui/api/login", json={"token": TOKEN}, headers={**CSRF, "X-Forwarded-Proto": "https"})
    assert response.status_code == 200
    header = next(item for item in response.headers.get_list("set-cookie") if item.startswith(COOKIE_NAME + "="))
    assert "; secure" in header.lower()
    response = client.post("/ui/api/login", json={"token": TOKEN}, headers={**CSRF, "X-Forwarded-Proto": "https, http"})
    header = next(item for item in response.headers.get_list("set-cookie") if item.startswith(COOKIE_NAME + "="))
    assert "; secure" in header.lower()


def test_login_rate_limit_counts_failed_attempts_per_ip(make_ui):
    client = make_ui(login_rate=2).client
    assert _login(client, token=WRONG_TOKEN).status_code == 401
    assert _login(client, token=WRONG_TOKEN).status_code == 401
    blocked = _login(client, token=WRONG_TOKEN)
    assert blocked.status_code == 429 and blocked.json()["error_code"] == "RATE_LIMITED"
    assert blocked.headers["retry-after"] == "60"
    assert "set-cookie" not in blocked.headers
    # 失败尝试的 IP 桶不能锁住有效 token：有效登录走独立 owner 桶。
    assert _login(client).status_code == 200


def test_login_success_rate_limit_uses_owner_bucket(make_ui):
    client = make_ui(login_rate=2).client
    assert _login(client).status_code == 200
    assert _login(client).status_code == 200
    blocked = _login(client)
    assert blocked.status_code == 429 and blocked.json()["error_code"] == "RATE_LIMITED"


def test_multi_token_without_admin_config_is_read_only(make_ui, ui_env):
    env = _logged_in(make_ui, tokens=(TOKEN, TOKEN_SECOND))
    state = env.client.get("/ui/api/state").json()
    assert state["role"] == "viewer" and state["can_manage"] is False
    response = env.client.post("/ui/api/order", json={"order": DEFAULT_ORDER}, headers=CSRF)
    assert response.status_code == 403 and response.json()["error_code"] == "FORBIDDEN"
    assert not ui_env.exists()


def test_explicit_admin_token_manages_while_other_token_is_viewer(make_ui, ui_env, monkeypatch):
    monkeypatch.setenv("SMART3W_ADMIN_TOKENS", TOKEN_SECOND)
    env = _logged_in(make_ui, tokens=(TOKEN, TOKEN_SECOND), **{})
    viewer_state = env.client.get("/ui/api/state").json()
    assert viewer_state["role"] == "viewer" and viewer_state["can_manage"] is False
    assert env.client.post("/ui/api/order", json={"order": DEFAULT_ORDER}, headers=CSRF).status_code == 403
    # 管理员可用 Bearer token 直接调用写接口。
    admin = {"Authorization": f"Bearer {TOKEN_SECOND}", **CSRF}
    state = env.client.get("/ui/api/state", headers=admin).json()
    assert state["role"] == "admin" and state["can_manage"] is True
    order = ["exa", "searxng", "deepseek", "tavily", "brave", "firecrawl", "yuanbao", "doubao", "anysearch"]
    response = env.client.post("/ui/api/order", json={"order": order}, headers=admin)
    assert response.status_code == 200, response.text
    assert response.json()["state"]["order"] == order
    assert ui_env.exists()


def test_admin_token_can_be_configured_without_mcp_token_list(make_ui, monkeypatch):
    monkeypatch.setenv("SMART3W_AUTH_TOKENS", TOKEN)
    monkeypatch.setenv("SMART3W_ADMIN_TOKEN", TOKEN_SECOND)
    env = _logged_in(make_ui, tokens=(TOKEN, TOKEN_SECOND))
    assert env.client.get("/ui/api/state").json()["can_manage"] is False
    other = env.client.get("/ui/api/state", headers={"Authorization": f"Bearer {TOKEN_SECOND}"}).json()
    assert other["can_manage"] is True


def test_insecure_local_mode_can_manage(make_ui):
    env = make_ui(tokens=(), allow_insecure=True)
    state = env.client.get("/ui/api/state")
    assert state.status_code == 200
    assert state.json()["role"] == "admin" and state.json()["can_manage"] is True


def test_request_rate_limit_applies_to_ui_and_mcp_owners(make_ui):
    env = _logged_in(make_ui, tokens=(TOKEN, TOKEN_SECOND), rate_limit=2)
    client = env.client
    assert client.get("/ui/api/state").status_code == 200
    assert client.get("/ui/api/state").status_code == 200
    blocked = client.get("/ui/api/state")
    assert blocked.status_code == 429 and blocked.json()["error_code"] == "RATE_LIMITED"
    assert blocked.headers["retry-after"] == "60"
    assert blocked.headers["cache-control"] == "no-store"
    mcp = client.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert mcp.status_code == 429 and mcp.json()["error_code"] == "RATE_LIMITED"
    # 另一个 token/owner 有自己的限流桶。
    other = client.get("/ui/api/state", headers={"Authorization": f"Bearer {TOKEN_SECOND}"})
    assert other.status_code == 200


def test_logout_revokes_session_and_clears_cookie(make_ui):
    env = _logged_in(make_ui)
    client = env.client
    raw_cookie = _cookie_from(_login(client))
    assert env.sessions.owner_for(raw_cookie) is not None
    no_csrf = client.post("/ui/api/logout")
    assert no_csrf.status_code == 403
    assert env.sessions.owner_for(raw_cookie) is not None
    response = client.post("/ui/api/logout", headers=CSRF)
    assert response.status_code == 200 and response.json() == {"success": True}
    assert env.sessions.owner_for(raw_cookie) is None
    header = next(item for item in response.headers.get_list("set-cookie") if item.startswith(COOKIE_NAME + "="))
    assert "max-age=0" in header.lower() and "path=/ui" in header.lower()
    assert client.get("/ui/api/state").status_code == 401
    # 手工重放撤销前的 Cookie 也不可用。
    replay = client.get("/ui/api/state", headers={"Cookie": f"{COOKIE_NAME}={raw_cookie}"})
    assert replay.status_code == 401 and replay.json()["error_code"] == "UI_AUTH_REQUIRED"
    # 撤销后的同一个浏览器可重新登录。
    assert _login(client).status_code == 200
    assert client.get("/ui/api/state").status_code == 200


def test_login_valid_configured_auth_tokens_by_default(make_ui):
    client = make_ui(tokens=()).client
    assert client.get("/ui/").status_code == 200
    login = _login(client)
    assert login.status_code == 401 and login.json()["error_code"] == "AUTH_REQUIRED"
    assert "set-cookie" not in login.headers
    for path, code in (("/ui/api/state", "UI_AUTH_REQUIRED"), ("/mcp", "AUTH_REQUIRED")):
        response = client.get(path)
        assert response.status_code == 401 and response.json()["error_code"] == code
    assert client.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 401


def test_allow_insecure_only_works_for_explicit_local_escape_hatch(make_ui):
    env = make_ui(tokens=(), allow_insecure=True)
    client = env.client
    login = _login(client)
    assert login.status_code == 200 and login.json() == {"success": True, "insecure": True}
    assert "set-cookie" not in login.headers
    assert client.get("/ui/api/state").status_code == 200
    assert client.get("/mcp").status_code == 200
    assert client.post("/ui/api/order", json={"order": DEFAULT_ORDER}).status_code == 403
    changed = client.post("/ui/api/order", json={"order": list(reversed(DEFAULT_ORDER))}, headers=CSRF)
    assert changed.status_code == 200 and changed.json()["state"]["order"] == list(reversed(DEFAULT_ORDER))
    # allow_insecure 只影响本机开发模式，不绕过 CSRF。
    assert client.post("/ui/api/order", json={"order": DEFAULT_ORDER}, headers=CSRF).status_code == 200


# ---------- 会话存储与挂载边界 ----------


def test_session_store_expiry_capacity_revoke_and_empty_token():
    now = [1000.0]
    store = ui.WebUISessionStore(ttl_seconds=60, max_sessions=2, clock=lambda: now[0])
    assert store.owner_for("") is None and store.owner_for("missing") is None
    first = store.create("alice")
    second = store.create("bob")
    assert first != second and store.owner_for(first) == "alice" and len(store) == 2
    assert store.owner_for(first) == "alice"
    now[0] = 1059.9
    assert store.owner_for(first) == "alice"
    now[0] = 1060.0
    assert store.owner_for(first) is None and len(store) == 1
    third = store.create("carol")
    fourth = store.create("dave")
    assert len(store) == 2 and store.owner_for(second) is None and store.owner_for(third) == "carol"
    store.revoke(third)
    assert store.owner_for(third) is None and store.owner_for(fourth) == "dave" and len(store) == 1
    store.revoke(None)
    assert len(store) == 1
    clamped = ui.WebUISessionStore(ttl_seconds=1, max_sessions=99999)
    assert clamped.ttl_seconds == 60 and clamped.max_sessions == 4096


def test_session_store_per_owner_quota_does_not_evict_other_owners():
    now = [1000.0]
    store = ui.WebUISessionStore(ttl_seconds=60, max_sessions=2, clock=lambda: now[0])
    bob = store.create("bob")
    alice_first = store.create("alice")
    now[0] += 1
    alice_second = store.create("alice")
    now[0] += 1
    # alice 超过每 owner 配额：只淘汰 alice 最早到期的会话，bob 的会话不受影响。
    alice_third = store.create("alice")
    assert store.owner_for(bob) == "bob"
    assert store.owner_for(alice_first) is None
    assert store.owner_for(alice_second) == "alice"
    assert store.owner_for(alice_third) == "alice"
    assert len(store) == 3


def test_session_store_total_capacity_only_rotates_same_owner_and_rejects_new_owner():
    now = [1000.0]
    store = ui.WebUISessionStore(ttl_seconds=60, max_sessions=1, clock=lambda: now[0], max_total_sessions=2)
    bob = store.create("bob")
    carol = store.create("carol")
    with pytest.raises(ui.WebUISessionCapacityError):
        store.create("alice")
    assert store.owner_for(bob) == "bob" and store.owner_for(carol) == "carol"
    assert len(store) == 2
    # 全表满时已有 owner 仍可轮换自己的旧会话，不能动其他 owner。
    bob_new = store.create("bob")
    assert store.owner_for(bob) is None
    assert store.owner_for(bob_new) == "bob" and store.owner_for(carol) == "carol"
    with pytest.raises(ui.WebUISessionCapacityError):
        store.create("alice")
    # 到期清理释放全表容量后，新 owner 可以正常创建。
    now[0] += 60
    alice = store.create("alice")
    assert len(store) == 1
    assert store.owner_for(alice) == "alice"
    assert store.owner_for(bob_new) is None and store.owner_for(carol) is None


def test_login_repeatedly_by_one_owner_keeps_other_owner_session(make_ui):
    env = make_ui(tokens=(TOKEN, TOKEN_SECOND), max_sessions=2)
    client = env.client
    bob_login = _login(client, token=TOKEN_SECOND)
    assert bob_login.status_code == 200
    bob_cookie = _cookie_from(bob_login)
    alice_cookies = []
    for _ in range(4):
        response = _login(client, token=TOKEN)
        assert response.status_code == 200
        alice_cookies.append(_cookie_from(response))
    assert env.sessions.owner_for(bob_cookie) == token_owner(TOKEN_SECOND)
    assert env.sessions.owner_for(alice_cookies[0]) is None
    assert env.sessions.owner_for(alice_cookies[1]) is None
    assert env.sessions.owner_for(alice_cookies[2]) == token_owner(TOKEN)
    assert env.sessions.owner_for(alice_cookies[3]) == token_owner(TOKEN)
    state = client.get("/ui/api/state", headers={"Cookie": f"{COOKIE_NAME}={bob_cookie}"})
    assert state.status_code == 200


def test_login_returns_503_when_total_session_capacity_is_full_and_no_own_session():
    store = ui.WebUISessionStore(ttl_seconds=3600, max_sessions=1, max_total_sessions=1)
    registry = TokenRegistry([TOKEN, TOKEN_SECOND])
    app = ui.build_webui_app(registry=registry, sessions=store, login_limiter=None)
    client = TestClient(app, base_url="http://testserver.local")
    first = client.post("/api/login", json={"token": TOKEN}, headers=CSRF)
    assert first.status_code == 200
    first_cookie = _cookie_from(first)
    blocked = client.post("/api/login", json={"token": TOKEN_SECOND}, headers=CSRF)
    assert blocked.status_code == 503
    assert blocked.json()["error_code"] == "SESSION_CAPACITY"
    assert blocked.headers["cache-control"] == "no-store"
    assert "set-cookie" not in blocked.headers
    # 容量拒绝不能驱逐已存在的其他 owner 会话。
    assert store.owner_for(first_cookie) == token_owner(TOKEN)
    assert len(store) == 1
    client.close()


def test_attach_webui_rejects_bad_apps_and_double_mount(ui_env):
    registry = TokenRegistry([TOKEN])
    with pytest.raises(TypeError):
        ui.attach_webui(object(), registry=registry)
    app = Starlette()
    ui.attach_webui(app, registry=registry, version=__version__)
    with pytest.raises(RuntimeError):
        ui.attach_webui(app, registry=registry)


def test_env_session_limits_are_bound_to_safe_ranges(ui_env, monkeypatch):
    monkeypatch.setenv("SMART3W_UI_SESSION_TTL", "5")
    monkeypatch.setenv("SMART3W_UI_MAX_SESSIONS", "0")
    monkeypatch.setenv("SMART3W_UI_LOGIN_RATE_LIMIT", "nonsense")
    app = Starlette()
    ui_app = ui.attach_webui(app, registry=TokenRegistry([TOKEN]), version=__version__)
    store = ui_app.state.webui_sessions
    assert store.ttl_seconds == 60 and store.max_sessions == 1
    monkeypatch.setenv("SMART3W_UI_SESSION_TTL", "9999999999")
    monkeypatch.setenv("SMART3W_UI_MAX_SESSIONS", "1000000")
    monkeypatch.setenv("SMART3W_UI_LOGIN_RATE_LIMIT", "0")
    ui_app = ui.attach_webui(Starlette(), registry=TokenRegistry([TOKEN]))
    assert ui_app.state.webui_sessions.ttl_seconds == 7 * 24 * 3600
    assert ui_app.state.webui_sessions.max_sessions == 4096


# ---------- 状态、排序、默认策略、免费与启停 ----------


def test_state_reports_defaults_metadata_and_environment_free_source(make_ui, monkeypatch):
    client = make_ui().client
    auth = {"Authorization": f"Bearer {TOKEN}"}
    state = client.get("/ui/api/state", headers=auth).json()
    assert state["version"] == __version__ and state["config_error"] == ""
    assert state["order"] == DEFAULT_ORDER and state["order_source"] == "default"
    assert state["free"] == {"providers": ["searxng"], "source": "default", "env_value": ""}
    assert state["strategy"] == {"mode": "searxng", "source": "env", "env_provider": "searxng", "webui_default": None}
    assert [item["name"] for item in state["providers"]] == DEFAULT_ORDER
    for item in state["providers"]:
        assert item["enabled"] is True and item["label"] and item["docs_url"].startswith("https://")
        assert item["key_count"] == len(item["keys"]) == 0
        if item["name"] == "searxng":
            assert item["available"] is True and item["supports_keys"] is False
            assert item["keyless"] is False and item["access_modes"] == ["anonymous"]
            assert item["anonymous_fingerprint"] == ""
        elif item["name"] in ("tavily", "exa", "firecrawl", "anysearch"):
            # 免 Key 匿名档可用：无密钥也显示可用，并公开匿名指纹供单独测试。
            assert item["available"] is True and item["supports_keys"] is True
            assert item["keyless"] is True
            assert item["access_modes"] == ["anonymous", "authenticated"]
            assert item["anonymous_fingerprint"] == anonymous_fingerprint(item["name"])
            assert item["endpoint"].startswith("https://") and item["key_envs"]
        else:
            assert item["available"] is False and item["supports_keys"] is True
            assert item["keyless"] is False and item["access_modes"] == ["authenticated"]
            assert item["anonymous_fingerprint"] == ""
            assert item["endpoint"].startswith("https://") and item["key_envs"]
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "exa, brave")
    monkeypatch.setenv("SMART3W_SEARCH_PROVIDER", "priority")
    state = client.get("/ui/api/state", headers=auth).json()
    assert state["free"]["providers"] == ["exa", "brave"] and state["free"]["source"] == "env"
    assert state["free"]["env_value"] == "exa, brave"
    assert state["strategy"]["mode"] == "priority" and state["strategy"]["source"] == "env"
    assert state["strategy"]["env_provider"] == "priority"
    assert all(item["free"] is (item["name"] in ("exa", "brave")) for item in state["providers"])


def test_order_update_persists_and_reorders_provider_cards(make_ui, ui_env):
    env = _logged_in(make_ui)
    client = env.client
    order = ["yuanbao", "exa", "brave", "searxng", "firecrawl", "tavily", "deepseek", "doubao", "anysearch"]
    response = client.post("/ui/api/order", json={"order": order}, headers=CSRF)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["state"]["order"] == order and payload["state"]["order_source"] == "webui"
    assert [item["name"] for item in payload["state"]["providers"]] == order
    assert ui_env.exists()
    # 重新登录/新客户端读取同一持久化状态。
    other = _logged_in(make_ui)
    state = other.client.get("/ui/api/state").json()
    assert state["order"] == order and state["order_source"] == "webui"
    # 别名输入规范化为正式名。
    aliased = [
        "exa-search",
        "deepseek",
        "tavily",
        "brave",
        "firecrawl",
        "yuanbao",
        "doubao-search",
        "any-search",
        "searx",
    ]
    response = other.client.post("/ui/api/order", json={"order": aliased}, headers=CSRF)
    assert response.status_code == 200
    assert response.json()["state"]["order"] == [
        "exa",
        "deepseek",
        "tavily",
        "brave",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
        "searxng",
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"order": "exa"},
        {"order": ["exa", "searxng"]},
        {"order": DEFAULT_ORDER[:-1]},
        {"order": DEFAULT_ORDER + ["exa"]},
        {"order": ["exa", "unknown", "searxng"]},
        {"order": [123] * 7},
    ],
)
def test_order_invalid_payloads_leave_configuration_unchanged(make_ui, payload):
    env = _logged_in(make_ui)
    response = env.client.post("/ui/api/order", json=payload, headers=CSRF)
    assert response.status_code in (400, 409), response.text
    assert response.json()["success"] is False
    state = env.client.get("/ui/api/state").json()
    assert state["order"] == DEFAULT_ORDER and state["order_source"] == "default"


def test_default_provider_modes_env_reset_and_validation(make_ui, monkeypatch):
    client = _logged_in(make_ui).client
    for value, mode in (
        ("free", "free"),
        ("priority", "priority"),
        ("auto", "auto"),
        ("multi", "multi"),
        ("deep", "deep"),
        ("exa", "exa"),
        ("exa-search", "exa"),
    ):
        response = client.post("/ui/api/default-provider", json={"value": value}, headers=CSRF)
        assert response.status_code == 200, response.text
        strategy = response.json()["state"]["strategy"]
        assert strategy["mode"] == mode and strategy["source"] == "webui" and strategy["webui_default"] == mode
    response = client.post("/ui/api/default-provider", json={"value": "env"}, headers=CSRF)
    assert response.status_code == 200, response.text
    strategy = response.json()["state"]["strategy"]
    assert strategy["source"] == "env" and strategy["webui_default"] is None and strategy["mode"] == "searxng"
    client.post("/ui/api/default-provider", json={"value": "free"}, headers=CSRF)
    monkeypatch.setenv("SMART3W_SEARCH_PROVIDER", "tavily")
    env_state = client.get("/ui/api/state").json()
    assert env_state["strategy"]["mode"] == "free" and env_state["strategy"]["env_provider"] == "tavily"
    client.post("/ui/api/default-provider", json={"value": "env"}, headers=CSRF)
    assert client.get("/ui/api/state").json()["strategy"]["mode"] == "tavily"
    for bad in ({"value": "bogus"}, {"value": 123}, {"value": ""}, {"value": "   "}, {"value": None}, {}):
        response = client.post("/ui/api/default-provider", json=bad, headers=CSRF)
        assert response.status_code in (400, 409) and response.json()["success"] is False


def test_page_exposes_single_and_multi_source_strategy_options(make_ui):
    client = make_ui().client
    html = client.get("/ui/").text
    assert "多源融合 · 均衡（multi，最多 3 个来源）" in html
    assert "多源融合 · 深度（deep，最多 6 个来源）" in html
    assert "options.push({ value: 'multi'" in html
    assert "options.push({ value: 'deep'" in html
    assert "if (mode === 'multi')" in html
    assert "if (mode === 'deep')" in html
    assert "已配置 API Key 的来源会使用认证档并可能消耗额度" in html
    # 单源策略仍然可显式选择，默认仍是跟随环境变量而非多源。
    assert "options.push({ value: 'free', label: '免费优先（free）' })" in html
    assert "options.push({ value: 'priority', label: '按卡片顺序（priority）' })" in html
    assert "var options = [{ value: 'env', label: '跟随环境变量（' + data.strategy.env_provider + '）' }];" in html
    assert "var strategySelect = document.getElementById('strategy-select');" in html


def test_free_providers_update_empty_override_aliases_and_validation(make_ui, monkeypatch):
    client = _logged_in(make_ui).client
    response = client.post("/ui/api/free-providers", json={"providers": ["brave", "searx", "brave"]}, headers=CSRF)
    assert response.status_code == 200, response.text
    state = response.json()["state"]
    assert state["free"]["providers"] == ["brave", "searxng"] and state["free"]["source"] == "webui"
    assert [item["name"] for item in state["providers"] if item["free"]] == ["searxng", "brave"]
    # 空列表是显式覆盖：不使用任何免费标记，也不回落到环境变量。
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "exa")
    response = client.post("/ui/api/free-providers", json={"providers": []}, headers=CSRF)
    assert response.status_code == 200
    state = response.json()["state"]
    assert (
        state["free"]["providers"] == [] and state["free"]["source"] == "webui" and state["free"]["env_value"] == "exa"
    )
    for bad in ({"providers": "exa"}, {"providers": ["exa", "nope"]}, {"providers": [1]}, {}):
        response = client.post("/ui/api/free-providers", json=bad, headers=CSRF)
        assert response.status_code in (400, 409) and response.json()["success"] is False
    assert client.get("/ui/api/state").json()["free"]["providers"] == []


def test_provider_enabled_toggle_and_alias_resolution(make_ui):
    env = _logged_in(make_ui)
    client = env.client
    response = client.post("/ui/api/providers/exa/enabled", json={"enabled": False}, headers=CSRF)
    assert response.status_code == 200, response.text
    state = response.json()["state"]
    assert _provider(state, "exa")["enabled"] is False
    assert [item["name"] for item in state["providers"] if not item["enabled"]] == ["exa"]
    response = client.post("/ui/api/providers/tavily-search/enabled", json={"enabled": False}, headers=CSRF)
    assert response.status_code == 404 and response.json()["error_code"] == "UNKNOWN_PROVIDER"
    response = client.post("/ui/api/providers/deepseek-search/enabled", json={"enabled": False}, headers=CSRF)
    assert response.status_code == 200 and _provider(response.json()["state"], "deepseek")["enabled"] is False
    response = client.post("/ui/api/providers/exa/enabled", json={"enabled": "false"}, headers=CSRF)
    assert response.status_code == 400 and response.json()["error_code"] == "INVALID_REQUEST"
    response = client.post("/ui/api/providers/exa/enabled", json={"enabled": True}, headers=CSRF)
    assert response.status_code == 200 and _provider(response.json()["state"], "exa")["enabled"] is True
    response = client.post("/ui/api/providers/unknown/enabled", json={"enabled": False}, headers=CSRF)
    assert response.status_code == 404 and response.json()["error_code"] == "UNKNOWN_PROVIDER"
    assert len(env.client.get("/ui/api/state").json()["providers"]) == len(DEFAULT_ORDER)


# ---------- 密钥管理、连通性测试 ----------


def test_add_key_masks_secret_supports_multiple_and_rejects_duplicates(make_ui, ui_env):
    env = _logged_in(make_ui)
    client = env.client
    first = "exa-unit-secret-0000000000000001"
    second = "exa-unit-secret-0000000000000002"
    response = client.post("/ui/api/providers/exa/keys", json={"key": "  " + first + "  "}, headers=CSRF)
    assert response.status_code == 200, response.text
    assert first not in response.text
    exa = _provider(response.json()["state"], "exa")
    assert exa["available"] is True and exa["key_count"] == 1 and len(exa["keys"]) == 1
    entry = exa["keys"][0]
    assert entry["fingerprint"] == key_fingerprint("exa", first)
    assert entry["source"] == "webui" and entry["removable"] is True
    assert entry["masked"] != first and first not in entry["masked"]
    duplicate = client.post("/ui/api/providers/exa/keys", json={"key": first}, headers=CSRF)
    assert duplicate.status_code == 409 and duplicate.json()["error_code"] == "KEY_DUPLICATE"
    assert first not in duplicate.text
    assert client.get("/ui/api/state").text.count("exa-secret-alpha") == 0
    response = client.post("/ui/api/providers/exa/keys", json={"key": second}, headers=CSRF)
    assert response.status_code == 200 and second not in response.text
    exa = _provider(response.json()["state"], "exa")
    assert exa["key_count"] == 2 and [item["fingerprint"] for item in exa["keys"]] == [
        key_fingerprint("exa", first),
        key_fingerprint("exa", second),
    ]
    # 写入的密钥保存在受控配置文件中，可用其他 provider 独立管理。
    saved = json.loads(ui_env.read_text(encoding="utf-8"))
    assert saved["keys"]["exa"] == [first, second]
    response = client.post(
        "/ui/api/providers/firecrawl-search/keys", json={"key": "firecrawl-unit-secret-0000000001"}, headers=CSRF
    )
    assert response.status_code == 200
    state = response.json()["state"]
    assert _provider(state, "firecrawl")["key_count"] == 1 and _provider(state, "firecrawl")["available"] is True
    assert _provider(state, "exa")["key_count"] == 2 and _provider(state, "tavily")["key_count"] == 0


def test_concurrent_duplicate_key_additions_only_one_succeeds(make_ui, ui_env, monkeypatch):
    env = _logged_in(make_ui)
    client = env.client
    key = "tavily-concurrent-secret-000000000001"
    workers = 8
    barrier = threading.Barrier(workers)

    original_key_entries = ui.provider_key_entries

    def stale_key_entries(_name, **kwargs):
        # 只干预添加接口的外层判空；随后 build_ui_state 读取真实状态。
        if kwargs:
            return original_key_entries(_name, **kwargs)
        # 强制所有请求都通过外层判空，再一起进入真正的配置写入。
        barrier.wait(timeout=10)
        return []

    monkeypatch.setattr(ui, "provider_key_entries", stale_key_entries)

    def add_one(_index):
        response = client.post("/ui/api/providers/tavily/keys", json={"key": key}, headers=CSRF)
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(add_one, range(workers)))

    statuses = sorted(status for status, _body in results)
    assert statuses == [200] + [409] * (workers - 1)
    duplicates = [body for status, body in results if status == 409]
    assert all(body["error_code"] == "KEY_DUPLICATE" for body in duplicates)
    assert all(key not in json.dumps(body, ensure_ascii=False) for _status, body in results)
    state = client.get("/ui/api/state").json()
    assert _provider(state, "tavily")["key_count"] == 1
    saved = json.loads(ui_env.read_text(encoding="utf-8"))
    assert saved["keys"]["tavily"] == [key]


def test_add_key_validation_and_error_codes(make_ui):
    client = _logged_in(make_ui).client
    for payload, status, code in (
        ({}, 400, "INVALID_REQUEST"),
        ({"key": 123}, 400, "INVALID_REQUEST"),
        ({"key": ""}, 400, "INVALID_REQUEST"),
        ({"key": "   "}, 400, "INVALID_REQUEST"),
        ({"key": "line1\nline2"}, 400, "INVALID_KEY"),
        ({"key": "bad\x00key"}, 400, "INVALID_KEY"),
        ({"key": "x" * 8193}, 400, "INVALID_KEY"),
    ):
        response = client.post("/ui/api/providers/tavily/keys", json=payload, headers=CSRF)
        assert response.status_code == status, (payload, response.text)
        assert response.json()["error_code"] == code
    response = client.post("/ui/api/providers/tavily/keys", json={"key": "tavily-unit-secret-0000000001"}, headers=CSRF)
    assert response.status_code == 200, response.text
    assert _provider(response.json()["state"], "tavily")["key_count"] == 1
    for path in ("searxng", "unknown"):
        response = client.post(f"/ui/api/providers/{path}/keys", json={"key": "anything-123456"}, headers=CSRF)
        assert response.status_code == (400 if path == "searxng" else 404)
        assert response.json()["error_code"] == ("KEY_NOT_APPLICABLE" if path == "searxng" else "UNKNOWN_PROVIDER")
    response = client.post(
        "/ui/api/providers/tavily/keys", content="key=abc", headers={**CSRF, "Content-Type": "text/plain"}
    )
    assert response.status_code == 415
    response = client.post(
        "/ui/api/providers/tavily/keys", content=b"not json", headers={**CSRF, "Content-Type": "application/json"}
    )
    assert response.status_code == 400 and response.json()["error_code"] == "INVALID_JSON"
    assert _provider(client.get("/ui/api/state").json(), "tavily")["key_count"] == 1


def test_env_keys_are_visible_masked_but_not_removable_or_duplicable(make_ui, monkeypatch):
    env_secret = "exa-env-unit-secret-00000000000001"
    webui_secret = "exa-webui-unit-secret-0000000001"
    monkeypatch.setenv("EXA_API_KEY", env_secret)
    monkeypatch.setenv("EXA_API_KEYS", "exa-env-second-0123456789abcdef")
    client = _logged_in(make_ui).client
    state = client.get("/ui/api/state").json()
    assert env_secret not in json.dumps(state)
    exa = _provider(state, "exa")
    assert exa["available"] is True and exa["key_count"] == 2
    assert [(item["source"], item["removable"]) for item in exa["keys"]] == [("env", False), ("env", False)]
    env_fp = key_fingerprint("exa", env_secret)
    duplicate = client.post("/ui/api/providers/exa/keys", json={"key": env_secret}, headers=CSRF)
    assert duplicate.status_code == 409 and duplicate.json()["error_code"] == "KEY_DUPLICATE"
    assert env_secret not in duplicate.text
    remove = client.delete(f"/ui/api/providers/exa/keys/{env_fp}", headers=CSRF)
    assert remove.status_code == 404 and remove.json()["error_code"] == "KEY_NOT_FOUND"
    assert "secret" not in remove.text.lower()
    state = client.get("/ui/api/state").json()
    assert _provider(state, "exa")["key_count"] == 2
    added = client.post("/ui/api/providers/exa/keys", json={"key": webui_secret}, headers=CSRF)
    assert added.status_code == 200 and webui_secret not in added.text
    keys = _provider(added.json()["state"], "exa")["keys"]
    assert [item["source"] for item in keys] == ["env", "env", "webui"]
    assert [item["removable"] for item in keys] == [False, False, True]
    assert keys[2]["fingerprint"] == key_fingerprint("exa", webui_secret)
    # 删除 env 指纹仍然失败；删除 WebUI 自己的密钥成功，env 密钥保留。
    assert client.delete(f"/ui/api/providers/exa/keys/{env_fp}", headers=CSRF).status_code == 404
    removed = client.delete(f"/ui/api/providers/exa/keys/{keys[2]['fingerprint']}", headers=CSRF)
    assert removed.status_code == 200 and webui_secret not in removed.text
    exa = _provider(removed.json()["state"], "exa")
    assert exa["key_count"] == 2 and all(item["source"] == "env" for item in exa["keys"])
    assert exa["available"] is True


def test_delete_key_valid_csrf_and_existing_webui_key(make_ui, ui_env):
    env = _logged_in(make_ui)
    client = env.client
    secret = "tavily-unit-secret-0000000000000001"
    added = client.post("/ui/api/providers/tavily/keys", json={"key": secret}, headers=CSRF)
    assert added.status_code == 200
    fp = _provider(added.json()["state"], "tavily")["keys"][0]["fingerprint"]
    no_csrf = client.delete(f"/ui/api/providers/tavily/keys/{fp}")
    assert no_csrf.status_code == 403 and no_csrf.json()["error_code"] == "CSRF_REQUIRED"
    assert _provider(client.get("/ui/api/state").json(), "tavily")["key_count"] == 1
    wrong_provider = client.delete(f"/ui/api/providers/exa/keys/{fp}", headers=CSRF)
    assert wrong_provider.status_code == 404 and wrong_provider.json()["error_code"] == "KEY_NOT_FOUND"
    bad_fp = client.delete("/ui/api/providers/tavily/keys/not-a-fingerprint", headers=CSRF)
    assert bad_fp.status_code == 404 and bad_fp.json()["error_code"] == "KEY_NOT_FOUND"
    ok = client.delete(f"/ui/api/providers/tavily/keys/{fp}", headers={**CSRF, "X-Forwarded-For": "203.0.113.9"})
    assert ok.status_code == 200 and secret not in ok.text
    assert _provider(ok.json()["state"], "tavily")["key_count"] == 0
    again = client.delete(f"/ui/api/providers/tavily/keys/{fp}", headers=CSRF)
    assert again.status_code == 404 and again.json()["error_code"] == "KEY_NOT_FOUND"
    saved = json.loads(ui_env.read_text(encoding="utf-8"))
    assert "tavily" not in saved["keys"]


def test_provider_connection_test_endpoint_uses_canonical_name_and_fingerprint(make_ui, monkeypatch):
    env = _logged_in(make_ui)
    client = env.client
    secret = "yuanbao-unit-secret-0000000000000001"
    added = client.post("/ui/api/providers/yuanbao-search/keys", json={"key": secret}, headers=CSRF)
    assert added.status_code == 200, added.text
    fp = _provider(added.json()["state"], "yuanbao")["keys"][0]["fingerprint"]
    calls = []
    result = {
        "success": True,
        "provider": "yuanbao",
        "ok": True,
        "message": "连接正常",
        "latency_ms": 12,
        "key_fingerprint": fp,
    }

    def fake_test(name, fingerprint):
        calls.append((name, fingerprint))
        return result

    monkeypatch.setattr(ui, "test_provider_connection", fake_test)
    response = client.post("/ui/api/providers/yuanbao-search/test", json={"fingerprint": fp}, headers=CSRF)
    assert response.status_code == 200 and response.json() == result
    assert calls == [("yuanbao", fp)]
    response = client.post("/ui/api/providers/exa/test", json={}, headers=CSRF)
    assert response.status_code == 200 and calls[-1] == ("exa", "")
    response = client.post("/ui/api/providers/yuanbao/test", json={"fingerprint": None}, headers=CSRF)
    assert response.status_code == 200 and calls[-1] == ("yuanbao", "")
    response = client.post(
        "/ui/api/providers/searxng/test", headers={**CSRF, "Content-Type": "application/json"}, content=b"{}"
    )
    assert response.status_code == 200 and calls[-1] == ("searxng", "")
    count = len(calls)
    for fingerprint in ("short", "0123456789abcdeg", 123, "0123456789ABCDEF"):
        response = client.post("/ui/api/providers/exa/test", json={"fingerprint": fingerprint}, headers=CSRF)
        assert response.status_code == 400, response.text
        assert response.json()["error_code"] == "INVALID_REQUEST"
    response = client.post("/ui/api/providers/searxng/test", json={"fingerprint": "0123456789abcdef"}, headers=CSRF)
    assert response.status_code == 400 and response.json()["error_code"] == "KEY_NOT_APPLICABLE"
    response = client.post("/ui/api/providers/unknown/test", json={}, headers=CSRF)
    assert response.status_code == 404 and response.json()["error_code"] == "UNKNOWN_PROVIDER"
    assert len(calls) == count
    # 测试节点需要登录与 CSRF。
    bare_test = client.post("/ui/api/providers/exa/test", json={})
    assert bare_test.status_code == 403 and bare_test.json()["error_code"] == "CSRF_REQUIRED"
    assert len(calls) == count
    assert make_ui().client.post("/ui/api/providers/exa/test", json={}, headers=CSRF).status_code == 401
    assert len(calls) == count
    # 测试失败结果应原样透传（不改变已保存密钥）。
    monkeypatch.setattr(
        ui,
        "test_provider_connection",
        lambda name, fingerprint: {"success": False, "provider": name, "ok": False, "message": "密钥无效"},
    )
    failed = client.post("/ui/api/providers/yuanbao/test", json={"fingerprint": fp}, headers=CSRF)
    assert failed.status_code == 200 and failed.json()["success"] is False and failed.json()["message"] == "密钥无效"
    assert _provider(client.get("/ui/api/state").json(), "yuanbao")["key_count"] == 1
    # 不提供 clear 行为：真实配置在测试失败后仍然保留。


def test_corrupt_config_is_reported_but_does_not_crash_state_or_mutations(make_ui, ui_env):
    ui_env.parent.mkdir(parents=True, exist_ok=True)
    ui_env.write_text("{broken json", encoding="utf-8")
    client = _logged_in(make_ui).client
    state = client.get("/ui/api/state")
    assert state.status_code == 200
    payload = state.json()
    assert payload["config_error"] and payload["order"] == DEFAULT_ORDER
    assert "{broken" not in payload["config_error"]
    for response in (
        client.post("/ui/api/order", json={"order": DEFAULT_ORDER}, headers=CSRF),
        client.post("/ui/api/providers/exa/keys", json={"key": "exa-unit-secret-0000000000000003"}, headers=CSRF),
        client.post("/ui/api/default-provider", json={"value": "free"}, headers=CSRF),
        client.post("/ui/api/searxng-instance", json={"url": "https://valid.example.com"}, headers=CSRF),
    ):
        assert response.status_code == 409 and response.json()["error_code"] == "CONFIG_ERROR"
    # 损坏文件不会被一次写操作悄悄覆盖。
    assert ui_env.read_text(encoding="utf-8") == "{broken json"


# ---------- SearXNG 实例地址编辑 ----------


def test_searxng_editor_markup_has_save_reset_and_current_instance(make_ui):
    page = make_ui().client.get("/ui/").text
    assert 'id="searxng-instance-input"' in page
    assert 'class="searxng-form"' in page
    assert 'data-action="reset-searxng"' in page
    assert "/api/searxng-instance" in page
    assert "saveSearxng" in page and "resetSearxng" in page


def test_searxng_instance_state_save_reset_and_persistence(make_ui, monkeypatch, ui_env):
    client = _logged_in(make_ui).client
    initial = client.get("/ui/api/state").json()
    assert initial["searxng"] == {
        "effective": "https://searxng.example.com:59826",
        "webui_value": None,
        "env_value": "",
        "default": "https://searxng.example.com:59826",
        "source": "default",
    }
    assert _provider(initial, "searxng")["endpoint"] == "https://searxng.example.com:59826"
    # 环境变量在尚未保存 WebUI 值时生效，并在状态中标明来源。
    monkeypatch.setenv("SEARXNG_INSTANCE", "https://env-instance.example.com/searx/")
    env_state = client.get("/ui/api/state").json()
    assert env_state["searxng"]["source"] == "env"
    assert env_state["searxng"]["effective"] == "https://env-instance.example.com/searx/"
    assert env_state["searxng"]["env_value"] == "https://env-instance.example.com/searx/"
    assert _provider(env_state, "searxng")["endpoint"] == "https://env-instance.example.com/searx/"
    # 保存地址不应覆盖其他 WebUI 设置，且会规范化尾部斜杠。
    order = ["exa", "searxng", "deepseek", "tavily", "brave", "firecrawl", "yuanbao", "doubao", "anysearch"]
    assert client.post("/ui/api/order", json={"order": order}, headers=CSRF).status_code == 200
    saved = client.post(
        "/ui/api/searxng-instance",
        json={"url": "  https://saved-instance.example.com/searx/  "},
        headers=CSRF,
    )
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["success"] is True
    state = payload["state"]
    assert state["searxng"] == {
        "effective": "https://saved-instance.example.com/searx",
        "webui_value": "https://saved-instance.example.com/searx",
        "env_value": "https://env-instance.example.com/searx/",
        "default": "https://searxng.example.com:59826",
        "source": "webui",
    }
    assert _provider(state, "searxng")["endpoint"] == "https://saved-instance.example.com/searx"
    assert state["order"] == order
    stored = json.loads(ui_env.read_text(encoding="utf-8"))
    assert stored["searxng_instance"] == "https://saved-instance.example.com/searx"
    assert stored["order"] == order
    # 新的登录会话（模拟页面重新加载/另一个浏览器）看到同一配置。
    other = _logged_in(make_ui).client
    persisted = other.get("/ui/api/state").json()
    assert persisted["searxng"]["source"] == "webui"
    assert persisted["searxng"]["effective"] == "https://saved-instance.example.com/searx"
    # null 清除 WebUI 覆盖：存在环境变量时跟随环境变量，否则使用内置默认。
    reset = other.post("/ui/api/searxng-instance", json={"url": None}, headers=CSRF)
    assert reset.status_code == 200 and reset.json()["success"] is True
    state = reset.json()["state"]
    assert state["searxng"]["source"] == "env"
    assert state["searxng"]["webui_value"] is None
    assert _provider(state, "searxng")["endpoint"] == "https://env-instance.example.com/searx/"
    stored = json.loads(ui_env.read_text(encoding="utf-8"))
    assert stored["searxng_instance"] is None and stored["order"] == order
    monkeypatch.delenv("SEARXNG_INSTANCE")
    default_state = other.get("/ui/api/state").json()
    assert default_state["searxng"]["source"] == "default"
    assert _provider(default_state, "searxng")["endpoint"] == "https://searxng.example.com:59826"


def test_searxng_instance_endpoint_rejects_bad_requests_without_writing(make_ui, monkeypatch, ui_env):
    env = _logged_in(make_ui)
    client = env.client
    for payload in ({}, {"url": 123}, {"url": ["https://example.com"]}, {"url": {"value": "x"}}):
        response = client.post("/ui/api/searxng-instance", json=payload, headers=CSRF)
        assert response.status_code == 400, response.text
        assert response.json()["error_code"] == "INVALID_REQUEST"
    leaked = "do-not-reflect-this-secret"
    for bad in (
        "ftp://search.example.com",
        "search.example.com",
        "https://user:" + leaked + "@search.example.com",
        "https://search.example.com/?token=" + leaked,
        "https://search.example.com:badport",
    ):
        response = client.post("/ui/api/searxng-instance", json={"url": bad}, headers=CSRF)
        assert response.status_code == 409, response.text
        assert response.json()["error_code"] == "CONFIG_ERROR"
        assert leaked not in response.text
    assert not ui_env.exists()
    assert _provider(client.get("/ui/api/state").json(), "searxng")["endpoint"] == "https://searxng.example.com:59826"
    # 写入需要登录与 CSRF；未登录的请求即使带 CSRF 也不能改地址。
    denied = client.post("/ui/api/searxng-instance", json={"url": "https://evil.example.com"})
    assert denied.status_code == 403 and denied.json()["error_code"] == "CSRF_REQUIRED"
    assert (
        make_ui()
        .client.post("/ui/api/searxng-instance", json={"url": "https://evil.example.com"}, headers=CSRF)
        .status_code
        == 401
    )
    assert not ui_env.exists()


# ---------- 运行期设置与只读额度查询 ----------


def test_runtime_and_unified_quota_panel_markup_and_page_hooks(make_ui):
    page = make_ui().client.get("/ui/").text
    for marker in (
        'id="runtime-form"',
        'id="runtime-fields"',
        'id="runtime-reset-btn"',
        'id="quota-title"',
        'id="quota-refresh-btn"',
        'id="quota-list"',
        'id="quota-status"',
        "/api/runtime-settings",
        "/api/provider-usage/query",
        "renderRuntime",
        "renderQuota",
        "refreshQuota",
        "clearQuota",
    ):
        assert marker in page
    assert "__CSP_NONCE__" not in page and "__SMART3W_VERSION__" not in page


def test_runtime_settings_state_update_reset_and_validation(make_ui, ui_env):
    client = _logged_in(make_ui).client
    initial = client.get("/ui/api/state").json()
    fields = {field["key"]: field for field in initial["runtime"]["fields"]}
    assert len(fields) == 14
    assert fields["search_count"]["value"] == 10
    assert fields["read_top"]["value"] == 0
    assert fields["fetch_timeout"]["value"] == 30
    assert fields["max_crawl_seconds"]["value"] == 110
    assert fields["crawl_max_depth"]["value"] == 1
    assert fields["crawl_max_pages"]["value"] == 20
    assert fields["cache_max_entries"]["value"] == 64
    assert fields["search_count"]["source"] == "default"
    assert fields["search_count"]["override"] is None
    assert not ui_env.exists()

    saved = client.post(
        "/ui/api/runtime-settings",
        json={"updates": {"search_count": 23, "crawl_max_depth": 4}},
        headers=CSRF,
    )
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["success"] is True
    updated = {field["key"]: field for field in payload["state"]["runtime"]["fields"]}
    assert updated["search_count"]["value"] == 23
    assert updated["search_count"]["source"] == "webui"
    assert updated["search_count"]["override"] == 23
    assert updated["crawl_max_depth"]["value"] == 4
    assert updated["crawl_max_depth"]["source"] == "webui"
    assert updated["fetch_timeout"]["value"] == 30
    assert updated["fetch_timeout"]["source"] == "default"
    stored = json.loads(ui_env.read_text(encoding="utf-8"))
    assert stored["runtime"] == {"search_count": 23, "crawl_max_depth": 4}

    before = ui_env.read_bytes()
    for payload_body, code in (
        ({}, "INVALID_REQUEST"),
        ({"updates": []}, "INVALID_REQUEST"),
        ({"updates": "search_count=1"}, "INVALID_REQUEST"),
        ({"updates": {"unknown_setting": 1}}, "INVALID_ARGUMENT"),
        ({"updates": {"search_count": 0}}, "INVALID_ARGUMENT"),
        ({"updates": {"search_count": 101}}, "INVALID_ARGUMENT"),
        ({"updates": {"search_count": True}}, "INVALID_ARGUMENT"),
        ({"updates": {"search_count": "10"}}, "INVALID_ARGUMENT"),
        ({"updates": {"crawl_max_depth": 6}}, "INVALID_ARGUMENT"),
        ({"updates": {"cache_max_entries": 0}}, "INVALID_ARGUMENT"),
    ):
        response = client.post("/ui/api/runtime-settings", json=payload_body, headers=CSRF)
        assert response.status_code == 400, response.text
        assert response.json()["error_code"] == code
        assert ui_env.read_bytes() == before

    # 单字段 null 清除覆盖；其他字段及其他 WebUI 配置保持不变。
    order = client.post("/ui/api/order", json={"order": list(reversed(DEFAULT_ORDER))}, headers=CSRF)
    assert order.status_code == 200
    cleared = client.post("/ui/api/runtime-settings", json={"updates": {"search_count": None}}, headers=CSRF)
    assert cleared.status_code == 200, cleared.text
    fields_after = {field["key"]: field for field in cleared.json()["state"]["runtime"]["fields"]}
    assert fields_after["search_count"]["value"] == 10
    assert fields_after["search_count"]["source"] == "default"
    assert fields_after["crawl_max_depth"]["value"] == 4
    stored = json.loads(ui_env.read_text(encoding="utf-8"))
    assert stored["runtime"] == {"crawl_max_depth": 4}
    assert stored["order"] == list(reversed(DEFAULT_ORDER))

    # 写入需要登录与 CSRF；被拒绝的请求不改配置。
    before = ui_env.read_bytes()
    assert client.post("/ui/api/runtime-settings", json={"updates": {"fetch_timeout": 40}}).status_code == 403
    assert (
        make_ui()
        .client.post("/ui/api/runtime-settings", json={"updates": {"fetch_timeout": 40}}, headers=CSRF)
        .status_code
        == 401
    )
    assert ui_env.read_bytes() == before


def test_provider_usage_query_endpoint_is_auth_csrf_protected_and_read_only(make_ui, monkeypatch, ui_env):
    calls = []

    def fake_query_all_usage():
        calls.append("query")
        return {
            "checked_at": "2026-12-22T06:00:00+00:00",
            "providers": [
                {
                    "provider": "tavily",
                    "label": "Tavily",
                    "status": "ok",
                    "supported": True,
                    "kind": "free_quota",
                    "summary": "本月剩余 998 / 1000 次",
                    "remaining": 998,
                    "limit": 1000,
                    "unit": "次",
                    "keys": [
                        {
                            "fingerprint": "0123456789abcdef",
                            "masked": "tvlv***16Lq",
                            "source": "env",
                            "source_label": "环境变量",
                            "status": "ok",
                            "summary": "剩余 998 / 1000 次",
                        }
                    ],
                    "docs_url": "https://docs.tavily.com/documentation/api-credits",
                },
                {
                    "provider": "brave",
                    "label": "Brave",
                    "status": "unsupported",
                    "supported": False,
                    "kind": "unavailable",
                    "summary": "需要管理员密钥查询套餐",
                    "keys": [],
                },
            ],
            "counts": {
                "total": 2,
                "ok": 1,
                "partial": 0,
                "error": 0,
                "missing_key": 0,
                "unsupported": 1,
            },
        }

    monkeypatch.setattr(ui, "query_all_usage", fake_query_all_usage)
    env = _logged_in(make_ui)
    client = env.client
    response = client.post("/ui/api/provider-usage/query", json={}, headers=CSRF)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["usage"] == fake_query_all_usage()
    calls[:] = []
    assert len(payload["usage"]["providers"]) == 2
    assert not ui_env.exists()

    # 空 JSON body 也按空对象处理；响应中的任何内容都由只读查询函数决定。
    empty_body = client.post(
        "/ui/api/provider-usage/query",
        headers={**CSRF, "Content-Type": "application/json"},
        content=b"",
    )
    assert empty_body.status_code == 200
    assert len(calls) == 1
    before_calls = len(calls)
    for invalid in ([], "text", 123):
        bad = client.post("/ui/api/provider-usage/query", json=invalid, headers=CSRF)
        assert bad.status_code == 400 and bad.json()["error_code"] == "INVALID_REQUEST"
    assert len(calls) == before_calls
    assert not ui_env.exists()

    # 未带 CSRF 或未登录时不会触发任何上游额度请求。
    denied = client.post("/ui/api/provider-usage/query", json={})
    assert denied.status_code == 403 and denied.json()["error_code"] == "CSRF_REQUIRED"
    unauthenticated = make_ui().client.post("/ui/api/provider-usage/query", json={}, headers=CSRF)
    assert unauthenticated.status_code == 401
    assert len(calls) == before_calls


# ---------- 本地免费额度估算 ----------


QUOTA_NOW = datetime(2026, 12, 22, 8, 0, 45, tzinfo=timezone.utc)


def _freeze_quota_clock(monkeypatch):
    real_as_utc = quota_ledger._as_utc
    monkeypatch.setattr(
        quota_ledger,
        "_as_utc",
        lambda now=None: QUOTA_NOW if now is None else real_as_utc(now),
    )


def _local_item(state: dict, key: str) -> dict:
    return next(item for item in state["local_quota"]["items"] if item["key"] == key)


def test_unified_quota_panel_markup_and_source_labels(make_ui):
    page = make_ui().client.get("/ui/").text
    for marker in (
        'id="quota-title"',
        'id="quota-list"',
        'id="quota-banner"',
        'id="quota-status"',
        'id="quota-refresh-btn"',
        "buildQuotaRows",
        "renderQuota",
        "refreshQuota",
        "clearQuota",
        "实际 · 官方查询",
        "测算 · 本地估算",
        "无官方实时值",
        "本地用量账本无法读取",
        "搜索剩余额度",
        "不是服务商官方余额",
    ):
        assert marker in page, marker
    # 本地测算与官方查询必须合并在同一个额度面板里，不再各自渲染一组卡片。
    assert page.count('aria-labelledby="quota-title"') == 1
    assert page.count('id="quota-refresh-btn"') == 1
    for legacy in (
        'id="local-quota-title"',
        'id="local-quota-list"',
        'id="local-quota-refresh-btn"',
        'id="usage-title"',
        'id="usage-list"',
        'id="usage-query-btn"',
        'id="usage-status"',
        "renderLocalQuota",
        "refreshLocalQuota",
        "clearLocalQuota",
        "renderUsage",
        "queryUsage",
        "clearUsage",
    ):
        assert legacy not in page, legacy
    assert page.index('id="quota-title"') < page.index('id="quota-refresh-btn"') < page.index('id="quota-list"')
    assert 'id="quota-refresh-btn" type="button"' in page
    assert 'quotaRefreshBtn.addEventListener("click", refreshQuota)' in page
    assert "buildQuotaRows(quota, usage)" in page
    assert "renderQuota();" in page
    assert "GET /api/state" not in page  # 只应通过 api('/api/state') 调用
    assert "api('/api/state')" in page
    assert "/api/provider-usage/query" in page
    # CSP 的 style-src 只允许 nonce 样式块：进度条必须用原生 progress + CSS 伪元素，
    # 不能靠 style="width:..." 内联样式（浏览器会拦截导致进度条永远为空）。
    assert '<progress class="quota-bar' in page
    assert "quota-bar-fill" not in page
    assert not re.search(r"\sstyle\s*=", page)


def test_local_quota_state_tracks_confirmed_usage_without_counting_dashboard_reads(make_ui, monkeypatch, ui_env):
    _freeze_quota_clock(monkeypatch)
    client = _logged_in(make_ui).client
    initial = client.get("/ui/api/state")
    assert initial.status_code == 200, initial.text
    initial_state = initial.json()
    initial_quota = initial_state["local_quota"]
    assert initial_quota["readable"] is True and initial_quota["error"] == ""
    assert initial_quota["estimate_only"] is True and initial_quota["official"] is False
    assert "非官方实时余额" in initial_quota["notice"] and "以服务商控制台为准" in initial_quota["notice"]
    assert [item["key"] for item in initial_quota["items"]] == ["yuanbao", "doubao", "anysearch"]
    assert [(item["limit"], item["used"], item["remaining"]) for item in initial_quota["items"]] == [
        (2000, 0, 2000),
        (500, 0, 500),
        (2000, 0, 2000),
    ]
    assert all(item["estimate_only"] is True and item["official"] is False for item in initial_quota["items"])
    assert initial_quota["generated_at"] == QUOTA_NOW.isoformat()
    # 仅查看状态或刷新页面绝不创建账本、绝不消耗额度，也不创建单独的 provider 配置文件。
    assert not quota_ledger.quota_ledger_path().exists()
    assert not ui_env.exists()
    assert client.get("/ui/api/state").json()["local_quota"]["items"] == initial_quota["items"]
    assert not quota_ledger.quota_ledger_path().exists()

    # 豆包搜索与豆包搜索 Fetch 是同一个共享桶；AnySearch 和元宝按各自周期计。
    assert quota_ledger.record_quota_usage("yuanbao") is True
    for _ in range(3):
        assert quota_ledger.record_quota_usage("doubao_fetch") is True
    for _ in range(2):
        assert quota_ledger.record_quota_usage("doubao") is True
    for _ in range(4):
        assert quota_ledger.record_quota_usage("anysearch") is True
    loaded = client.get("/ui/api/state").json()
    yuanbao = _local_item(loaded, "yuanbao")
    doubao = _local_item(loaded, "doubao")
    anysearch = _local_item(loaded, "anysearch")
    assert (yuanbao["limit"], yuanbao["used"], yuanbao["remaining"]) == (2000, 1, 1999)
    assert (doubao["limit"], doubao["used"], doubao["remaining"]) == (500, 5, 495)
    assert (anysearch["limit"], anysearch["used"], anysearch["remaining"]) == (2000, 4, 1996)
    assert doubao["providers"] == ["doubao", "doubao_fetch"]
    assert yuanbao["last_used_at"] == QUOTA_NOW.isoformat()
    assert yuanbao["reset_basis"] == "每自然月 1 日 00:00（北京时间）重置"
    assert doubao["reset_basis"] == "每月 1 日 00:00（北京时间）重置"
    assert anysearch["reset_basis"] == "每日 00:00 UTC（北京时间 08:00）重置"
    assert yuanbao["next_reset_local"] == "2027-01-01 00:00 北京时间"
    assert anysearch["next_reset_local"] == "2026-12-23 00:00 UTC"
    assert "2,000 次/天" in anysearch["rule_note"]
    assert "2,000 次/自然月" in yuanbao["rule_note"]
    assert "共享" in doubao["rule_note"] and "500 次" in doubao["rule_note"]
    assert "仅统计" in anysearch["estimate_note"]
    # 刷新面板 / 再次打开控制台不会增加用量，也不会调用任何真实上游。
    for _ in range(3):
        refreshed = client.get("/ui/api/state").json()
        assert [(i["key"], i["used"]) for i in refreshed["local_quota"]["items"]] == [
            ("yuanbao", 1),
            ("doubao", 5),
            ("anysearch", 4),
        ]
    assert not ui_env.exists()
    ledger_file = quota_ledger.quota_ledger_path()
    assert ledger_file.exists() and ledger_file.parent == ui_env.parent
    saved = json.loads(ledger_file.read_text(encoding="utf-8"))
    assert set(saved["buckets"]) == {"yuanbao", "doubao", "anysearch"}
    assert list(ledger_file.parent.glob("*.tmp")) == []


def test_unreadable_local_ledger_is_reported_as_unknown_without_overwrite(make_ui, monkeypatch):
    _freeze_quota_clock(monkeypatch)
    ledger_file = quota_ledger.quota_ledger_path()
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"version": 1, "buckets": {'
    ledger_file.write_bytes(corrupt)
    client = _logged_in(make_ui).client
    response = client.get("/ui/api/state")
    assert response.status_code == 200, response.text
    quota = response.json()["local_quota"]
    assert quota["readable"] is False
    assert "不是有效 JSON" in quota["error"]
    assert quota["official"] is False and quota["estimate_only"] is True
    assert len(quota["items"]) == 3
    for item in quota["items"]:
        assert item["used"] is None and item["remaining"] is None and item["over_limit"] is None
    # 打开控制台或尝试计量新调用都不会把损坏账本重写为 0 或部分数据。
    assert quota_ledger.record_quota_usage("yuanbao") is False
    assert client.get("/ui/api/state").json()["local_quota"]["readable"] is False
    assert ledger_file.read_bytes() == corrupt
    assert list(ledger_file.parent.glob("*.tmp")) == []


def test_local_quota_state_is_not_exposed_without_login(make_ui):
    response = make_ui().client.get("/ui/api/state")
    assert response.status_code == 401
    assert "local_quota" not in response.text
    page = make_ui().client.get("/ui/").text
    assert "renderQuota" in page  # 前端函数存在，但真实数据只由受保护的 /api/state 返回。
    assert '"local_quota"' not in page
    assert not quota_ledger.quota_ledger_path().exists()


def test_cache_metrics_panel_markup_and_page_hooks(make_ui):
    page = make_ui().client.get("/ui/").text
    for element_id in ("cache-metrics-title", "cache-metrics-summary", "cache-metrics-grid", "cache-metrics-events"):
        assert f'id="{element_id}"' in page
    for hook in ("renderCacheMetrics", "cacheMetricsGrid", "cacheMetricsSummary", "cacheMetricsEvents"):
        assert hook in page
    assert "抓取缓存与回源指标" in page
    assert "renderCacheMetrics(data.cache_metrics)" in page


def test_cache_metrics_state_reports_shared_stats_without_cached_content_or_keys(make_ui, ui_env, monkeypatch):
    import smart3w_cache_metrics as metrics
    from smart3w_fetch_cache import PersistentFetchCache

    cache_file = ui_env.parent / "shared_cache.json"
    monkeypatch.setenv("SMART3W_FETCH_CACHE_FILE", str(cache_file))
    secret_body = "CACHED_BODY_SHOULD_NEVER_APPEAR_IN_STATE"
    secret_key = "provider-key-should-never-appear-0123456789"
    monkeypatch.setenv("EXA_API_KEY", secret_key)
    from smart3w_runtime_settings import set_runtime_settings

    metrics.reset_metrics()
    try:
        set_runtime_settings({"cache_max_entries": 3})
        store = PersistentFetchCache(cache_file, max_entries=3)
        assert store.put("unit-key", {"success": True, "url": "https://example.test/private", "content": secret_body})
        assert store.lookup("unit-key") is not None
        assert store.record_event("revalidated", 2)
        metrics.record_event(metrics.EVENT_FETCH_REQUEST)
        metrics.record_event(metrics.EVENT_MEMORY_HIT)
        response = _logged_in(make_ui).client.get("/ui/api/state")
        assert response.status_code == 200
        snap = response.json()["cache_metrics"]
        assert snap["persistent_cache_enabled"] is True
        runtime_fields = {f["key"]: f for f in response.json()["runtime"]["fields"]}
        assert runtime_fields["cache_max_entries"]["value"] == 3
        assert snap["events"]["fetch_request"] == 1
        assert snap["events"]["memory_hit"] == 1
        assert snap["rates"]["cache_hit_rate"] == 1.0
        assert snap["rates"]["fresh_hit_rate"] == 1.0
        assert snap["rates"]["memory_hit_rate"] == 1.0
        assert snap["rates"]["disk_hit_rate"] == 0.0
        assert snap["rates"]["upstream_request_rate"] == 0.0
        shared = snap["store"]
        assert shared["entries"] == 1 and shared["max_entries"] == 3
        assert shared["lookup_hits"] == 1 and shared["stores"] == 1
        assert shared["events"]["revalidated"] == 2
        assert secret_body not in response.text and secret_key not in response.text
        assert "example.test/private" not in response.text
    finally:
        metrics.reset_metrics()


def test_cache_metrics_state_is_auth_protected_and_defaults_disabled(make_ui, monkeypatch):
    import smart3w_cache_metrics as metrics

    monkeypatch.delenv("SMART3W_FETCH_CACHE_FILE", raising=False)
    metrics.reset_metrics()
    try:
        metrics.record_event(metrics.EVENT_FETCH_REQUEST)
        response = _logged_in(make_ui).client.get("/ui/api/state")
        snap = response.json()["cache_metrics"]
        assert snap["persistent_cache_enabled"] is False
        assert "store" not in snap
        assert snap["events"]["fetch_request"] == 1
        assert snap["rates"]["upstream_request_rate"] == 0.0
        assert snap["rates"]["cache_hit_rate"] == 0.0
        for key in (
            "memory_hit_rate",
            "disk_hit_rate",
            "revalidated_rate",
            "coalesced_rate",
            "fresh_hit_rate",
            "origin_body_rate",
        ):
            assert snap["rates"][key] == 0.0
        assert snap["rates"]["not_modified_rate"] is None
        anonymous = make_ui().client.get("/ui/api/state")
        assert anonymous.status_code == 401 and "cache_metrics" not in anonymous.text
    finally:
        metrics.reset_metrics()


def test_activity_panel_markup_and_page_hooks(make_ui):
    page = make_ui().client.get("/ui/").text
    for element_id in ("activity-title", "activity-summary", "activity-grid", "activity-list", "activity-events"):
        assert f'id="{element_id}"' in page
    for hook in ("renderActivity", "activityGrid", "activitySummary", "activityList", "activityEvents"):
        assert hook in page
    assert "搜索活动轨迹" in page
    assert "renderActivity(data.activity)" in page
    # 活动数据只经认证后的 /api/state 返回，页面静态 HTML 不内嵌事件。
    assert '"activity":' not in page


def test_activity_state_is_auth_protected_and_redacted(make_ui, monkeypatch):
    import smart3w_activity as activity

    monkeypatch.delenv("SMART3W_ACTIVITY_LOG", raising=False)
    activity.reset_activity()
    long_query = "alpha beta gamma delta " * 12 + "FULL_QUERY_TAIL_MARKER"
    secret_value = "WEBUI_ACTIVITY_SECRET_VALUE_42"
    try:
        with activity.activity_call(long_query + " api_key=" + secret_value, owner=token_owner(TOKEN)) as call:
            activity.record_engine("tavily", status="ok", result_count=2, latency_ms=12)
            call.finish(status="ok", result_count=2, provider="tavily", latency_ms=18)
        anonymous = make_ui().client.get("/ui/api/state")
        assert anonymous.status_code == 401 and "activity" not in anonymous.text
        response = _logged_in(make_ui).client.get("/ui/api/state")
        assert response.status_code == 200
        snap = response.json()["activity"]
        assert snap["enabled"] is True
        assert snap["totals"]["calls"] == 1 and snap["totals"]["engines"] == 1
        kinds = {item["kind"] for item in snap["recent"]}
        assert kinds == {"call", "engine"}
        call_record = next(item for item in snap["recent"] if item["kind"] == "call")
        assert call_record["queryPreview"].endswith("…")
        assert len(call_record["queryPreview"]) <= 80
        assert long_query not in response.text
        assert "FULL_QUERY_TAIL_MARKER" not in response.text
        assert secret_value not in response.text
        assert "results" not in snap and "content" not in snap
    finally:
        activity.reset_activity()


# ---------- 状态/配置读写不阻塞事件循环 ----------


def _record_offloaded_work(monkeypatch):
    """记录 run_in_threadpool 的调用线程（事件循环）与 build_ui_state 的执行线程。"""
    events = []
    loop_threads = []
    original_run = ui.run_in_threadpool
    original_build = ui.build_ui_state

    async def recording_run(func, *args, **kwargs):
        loop_threads.append(threading.get_ident())
        return await original_run(func, *args, **kwargs)

    def recording_build(version: str = ""):
        events.append(("state", threading.get_ident()))
        return original_build(version)

    monkeypatch.setattr(ui, "run_in_threadpool", recording_run)
    monkeypatch.setattr(ui, "build_ui_state", recording_build)
    return events, loop_threads


def test_state_reads_run_off_event_loop_thread(make_ui, monkeypatch):
    env = _logged_in(make_ui)
    events, loop_threads = _record_offloaded_work(monkeypatch)
    response = env.client.get("/ui/api/state")
    assert response.status_code == 200
    assert response.json()["providers"]
    assert len(loop_threads) == 1
    assert [kind for kind, _ in events] == ["state"]
    loop_thread = loop_threads[0]
    worker_thread = events[0][1]
    assert loop_thread != threading.get_ident()
    assert worker_thread != loop_thread
    assert worker_thread != threading.get_ident()


@pytest.mark.parametrize(
    ("path", "payload", "mutation_attr"),
    [
        ("/ui/api/order", {"order": list(reversed(DEFAULT_ORDER))}, "set_provider_order"),
        ("/ui/api/default-provider", {"value": "deepseek"}, "set_default_provider"),
        ("/ui/api/free-providers", {"providers": ["brave", "exa"]}, "set_free_providers"),
        ("/ui/api/searxng-instance", {"url": "https://searxng.example.com:59826"}, "set_searxng_instance"),
        ("/ui/api/runtime-settings", {"updates": {"fetch_timeout": 40}}, "set_runtime_settings"),
        ("/ui/api/providers/exa/enabled", {"enabled": False}, "set_provider_enabled"),
        ("/ui/api/providers/exa/keys", {"key": "exa-unit-secret-0000000000000077"}, "add_provider_key"),
    ],
)
def test_config_mutations_and_state_snapshot_run_off_loop_in_one_worker(
    make_ui, monkeypatch, path, payload, mutation_attr
):
    env = _logged_in(make_ui)
    events, loop_threads = _record_offloaded_work(monkeypatch)
    original_mutation = getattr(ui, mutation_attr)
    mutation_calls = []

    def recording_mutation(*args, **kwargs):
        mutation_calls.append(args)
        events.append(("mutation", threading.get_ident()))
        return original_mutation(*args, **kwargs)

    monkeypatch.setattr(ui, mutation_attr, recording_mutation)
    response = env.client.post(path, json=payload, headers=CSRF)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True and body["state"]["providers"]
    assert len(mutation_calls) == 1
    assert len(loop_threads) == 1
    assert [kind for kind, _ in events] == ["mutation", "state"]
    loop_thread = loop_threads[0]
    mutation_thread = events[0][1]
    state_thread = events[1][1]
    assert mutation_thread == state_thread
    assert mutation_thread != loop_thread
    assert mutation_thread != threading.get_ident()


def test_key_deletion_and_state_snapshot_run_off_loop_in_one_worker(make_ui, monkeypatch):
    env = _logged_in(make_ui)
    secret = "exa-unit-secret-0000000000000088"
    added = env.client.post("/ui/api/providers/exa/keys", json={"key": secret}, headers=CSRF)
    assert added.status_code == 200
    fingerprint = key_fingerprint("exa", secret)
    events, loop_threads = _record_offloaded_work(monkeypatch)
    original_remove = ui.remove_provider_key
    removed = []

    def recording_remove(name, fp):
        events.append(("mutation", threading.get_ident()))
        removed.append((name, fp))
        return original_remove(name, fp)

    monkeypatch.setattr(ui, "remove_provider_key", recording_remove)
    response = env.client.delete(f"/ui/api/providers/exa/keys/{fingerprint}", headers=CSRF)
    assert response.status_code == 200, response.text
    assert secret not in response.text
    assert _provider(response.json()["state"], "exa")["key_count"] == 0
    assert removed == [("exa", fingerprint)]
    assert [kind for kind, _ in events] == ["mutation", "state"]
    assert len(loop_threads) == 1
    assert events[0][1] == events[1][1]
    assert events[0][1] != loop_threads[0]


def test_duplicate_key_rejection_from_worker_keeps_error_contract(make_ui, monkeypatch):
    env = _logged_in(make_ui)
    secret = "exa-unit-secret-0000000000000099"
    first = env.client.post("/ui/api/providers/exa/keys", json={"key": secret}, headers=CSRF)
    assert first.status_code == 200
    events, loop_threads = _record_offloaded_work(monkeypatch)
    original_entries = ui.provider_key_entries

    def recording_entries(name):
        events.append(("entries", threading.get_ident()))
        return original_entries(name)

    def fail_add(*args, **kwargs):
        raise AssertionError("duplicate key must not be added")

    monkeypatch.setattr(ui, "provider_key_entries", recording_entries)
    monkeypatch.setattr(ui, "add_provider_key", fail_add)
    duplicate = env.client.post("/ui/api/providers/exa/keys", json={"key": secret}, headers=CSRF)
    assert duplicate.status_code == 409
    assert duplicate.json()["error_code"] == "KEY_DUPLICATE"
    assert secret not in duplicate.text
    assert [kind for kind, _ in events] == ["entries"]
    assert len(loop_threads) == 1
    assert events[0][1] != loop_threads[0]


def test_corrupt_config_error_from_worker_keeps_409_contract(make_ui, ui_env, monkeypatch):
    env = _logged_in(make_ui)
    ui_env.parent.mkdir(parents=True, exist_ok=True)
    ui_env.write_text("{broken json", encoding="utf-8")
    events, loop_threads = _record_offloaded_work(monkeypatch)
    state_response = env.client.get("/ui/api/state")
    assert state_response.status_code == 200
    assert state_response.json()["config_error"]
    mutation = env.client.post("/ui/api/order", json={"order": DEFAULT_ORDER}, headers=CSRF)
    assert mutation.status_code == 409 and mutation.json()["error_code"] == "CONFIG_ERROR"
    assert "{broken" not in mutation.text
    assert [kind for kind, _ in events] == ["state"]
    assert len(loop_threads) == 2
    assert events[0][1] != loop_threads[0]
    assert all(thread != threading.get_ident() for thread in loop_threads)
    assert ui_env.read_text(encoding="utf-8") == "{broken json"
