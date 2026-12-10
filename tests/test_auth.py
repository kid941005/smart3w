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


def _client(app):
    from starlette.testclient import TestClient

    return TestClient(app)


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


def test_middleware_without_tokens_serves_anonymous_requests():
    seen = {}

    async def app(scope, receive, send):
        seen["owner"] = auth.current_owner()
        await _ok_app(scope, receive, send)

    wrapped = auth.BearerAuthMiddleware(
        app, auth.TokenRegistry([]), auth.AuthRateLimiter(limit_per_minute=1), version="1.2.3"
    )
    client = _client(wrapped)
    assert client.get("/mcp").status_code == 200
    assert seen["owner"] == auth.OWNER_LOCAL
    assert client.get("/healthz").json() == {"status": "ok", "version": "1.2.3"}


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

    wrapped = auth.BearerAuthMiddleware(
        app, auth.TokenRegistry([GOOD_TOKEN]), version="1.2.3"
    )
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
