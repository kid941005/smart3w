"""集中脱敏模块的离线测试。"""

from __future__ import annotations

import smart3w_live_benchmark as live
from smart3w_redact import (
    REDACTED,
    environment_secrets,
    redact_proxy_url,
    redact_secrets,
    sanitize_error,
)


def test_known_env_and_extra_secrets_are_replaced_exactly(monkeypatch):
    monkeypatch.setenv("DEMO_SERVICE_API_KEY", "fake-service-key-11111111")
    monkeypatch.setenv("DEMO_AUTH_TOKEN", "fake-auth-token-22222222")
    monkeypatch.setenv("DEMO_CLIENT_SECRET", "fake-client-secret-33333333")
    monkeypatch.setenv("DEMO_BEARER_VALUE", "fake-bearer-value-44444444")
    monkeypatch.setenv("DEMO_SHORT_TOKEN", "short")

    found = environment_secrets()
    assert "fake-service-key-11111111" in found
    assert "fake-auth-token-22222222" in found
    assert "fake-client-secret-33333333" in found
    assert "fake-bearer-value-44444444" in found
    assert "short" not in found

    raw = (
        "env=fake-service-key-11111111 token=fake-auth-token-22222222 "
        "secret=fake-client-secret-33333333 bearer=fake-bearer-value-44444444 "
        "short=short extra=fake-extra-secret-55555555 "
        "https://example.com/?opaque=fake-service-key-11111111"
    )
    cleaned = redact_secrets(raw, extra_secrets=["fake-extra-secret-55555555"])
    for secret in (
        "fake-service-key-11111111",
        "fake-auth-token-22222222",
        "fake-client-secret-33333333",
        "fake-bearer-value-44444444",
        "fake-extra-secret-55555555",
    ):
        assert secret not in cleaned
    assert "short=short" in cleaned
    assert cleaned.count(REDACTED) == 6


def test_environment_secrets_scans_matching_names_and_splits_token_lists():
    env = {
        "OPENAI_API_KEY": "fake-openai-key-66666666",
        "MY_TOKEN": "abcdefghij",
        "SHORT_SECRET": "short",
        "NOT_CREDENTIAL_NAME": "irrelevant-value",
        "SMART3W_AUTH_TOKENS": "fake-auth-token-a1,fake-auth-token-b2",
    }
    found = environment_secrets(env)
    assert "fake-openai-key-66666666" in found
    assert "abcdefghij" in found
    assert "short" not in found
    assert "irrelevant-value" not in found
    assert "fake-auth-token-a1" in found
    assert "fake-auth-token-b2" in found
    assert "fake-auth-token-a1,fake-auth-token-b2" in found


def test_redaction_covers_common_secret_shapes():
    raw = "\n".join(
        [
            "Authorization: fake-authorization-value-19191919",
            "X-Api-Key: fake-header-key-88888888",
            "api_key=plain-api-key-secret",
            "secret_key: plain-secret-key-value",
            '{"token": "fake-json-token-99999999", "password": "fake-json-password-12121212"}',
            (
                "https://user:fake-proxy-pass-13131313@proxy.example.com:8080/path"
                "?api_key=query-api-secret&token=query-token-secret"
                "&key=query-key-secret"
            ),
            "sk-fake-key-abcdefgh12345",
            "pk-fake-key-abcdefgh12345",
            "ak-fake-key-abcdefgh12345",
            "https://example.com/key/not-a-query?page=2&sort=asc",
        ]
    )
    cleaned = redact_secrets(raw, extra_secrets=[])
    for leaked in (
        "fake-auth-bearer-77777777",
        "fake-header-key-88888888",
        "plain-api-key-secret",
        "plain-secret-key-value",
        "fake-json-token-99999999",
        "fake-json-password-12121212",
        "fake-proxy-pass-13131313",
        "query-api-secret",
        "query-token-secret",
        "query-key-secret",
        "sk-fake-key-abcdefgh12345",
        "pk-fake-key-abcdefgh12345",
        "ak-fake-key-abcdefgh12345",
    ):
        assert leaked not in cleaned
    assert "Authorization:" in cleaned
    assert "X-Api-Key:" in cleaned
    assert "https://[REDACTED]@proxy.example.com:8080/path" in cleaned
    assert "page=2&sort=asc" in cleaned
    assert "https://example.com/key/not-a-query" in cleaned


def test_redact_proxy_url_masks_userinfo_and_keeps_host():
    assert redact_proxy_url("http://user:fake-proxy-pass-13131313@127.0.0.1:8080") == "http://[REDACTED]@127.0.0.1:8080"
    assert (
        redact_proxy_url("socks5://user:fake-proxy-pass-13131313@proxy.example:1080")
        == "socks5://[REDACTED]@proxy.example:1080"
    )
    assert redact_proxy_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert redact_proxy_url("") == ""
    assert redact_proxy_url(None) == ""


def test_redaction_does_not_damage_ordinary_text_or_urls():
    raw = "GET https://example.com/docs/api?page=2&sort=asc&lang=zh returned 200; path /v1/keys/list; tokenizer=ok"
    assert redact_secrets(raw) == raw


def test_live_benchmark_reuses_shared_redaction():
    assert live.redact_secrets is redact_secrets
    assert live.sanitize_error is sanitize_error
    cleaned = live.sanitize_error(
        "Authorization: fake-authorization-value-19191919\napi_key=foo&key=bar",
        limit=80,
    )
    assert "\n" not in cleaned
    assert "fake-auth-bearer-77777777" not in cleaned
    assert "foo" not in cleaned
    assert "bar" not in cleaned
    assert live.sanitize_error(None) == ""
    assert live.sanitize_error("") == ""
    long_error = "x" * 500
    assert len(live.sanitize_error(long_error)) <= 280
    assert live.sanitize_error(long_error).endswith("…")
