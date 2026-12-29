"""Provider 健康管理：失败分类、冷却、多 key 轮换、持久化与诊断脱敏。"""

import json
import sys
from email.utils import formatdate
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_core as core  # noqa: E402
import smart3w_provider_health as health  # noqa: E402
import smart3w_search_providers as sp  # noqa: E402
from smart3w_query import parse_query  # noqa: E402

_ENV_NAMES = (
    "SMART3W_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "SMART3W_DEEPSEEK_API_KEYS",
    "DEEPSEEK_API_KEYS",
    "SMART3W_TAVILY_API_KEY",
    "TAVILY_API_KEY",
    "SMART3W_TAVILY_API_KEYS",
    "TAVILY_API_KEYS",
    "SMART3W_BRAVE_API_KEY",
    "BRAVE_SEARCH_API_KEY",
    "BRAVE_API_KEY",
    "SMART3W_BRAVE_API_KEYS",
    "BRAVE_SEARCH_API_KEYS",
    "BRAVE_API_KEYS",
    "SMART3W_SEARCH_PROVIDER",
    "SMART3W_SEARCH_FALLBACKS",
    "SMART3W_PROVIDER_HEALTH_FILE",
    "SMART3W_PROVIDER_COOLDOWN_MAX",
)


class _Clock:
    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def _isolated_provider_env(monkeypatch):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    health.reset_provider_health()
    yield
    health.reset_provider_health()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 120.0),
        ("0", 0.0),
        (" 1.5 ", 1.5),
        (30, 30.0),
        ("-1", None),
        ("nan", None),
        ("inf", None),
        ("soon", None),
        (None, None),
        (True, None),
        (-2, None),
        ("", None),
    ],
)
def test_parse_retry_after_numbers_and_invalid(value, expected):
    assert health.parse_retry_after(value, now=1000.0) == expected


def test_parse_retry_after_http_date():
    header = formatdate(1000.0 + 90.0, usegmt=True)
    assert health.parse_retry_after(header, now=1000.0) == pytest.approx(90.0, abs=1.0)
    assert health.parse_retry_after(header, now=2000.0) == 0.0


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"code": "TIMEOUT"}, health.TIMEOUT),
        ({"code": "NETWORK_ERROR"}, health.NETWORK),
        ({"code": "INVALID_JSON"}, health.INVALID_RESPONSE),
        ({"code": "RESPONSE_TOO_LARGE"}, health.INVALID_RESPONSE),
        ({"status": 401, "code": "HTTP_401"}, health.AUTH),
        ({"status": 403, "code": "HTTP_403", "provider_message": "Cloudflare challenge required"}, health.BOT_WALL),
        ({"status": 403, "code": "HTTP_403", "provider_message": "insufficient balance"}, health.QUOTA),
        ({"status": 402, "code": "HTTP_402"}, health.QUOTA),
        ({"status": 429, "code": "HTTP_429", "provider_message": "insufficient quota"}, health.QUOTA),
        ({"status": 429, "code": "HTTP_429"}, health.RATE_LIMIT),
        ({"status": 408, "code": "HTTP_408"}, health.TIMEOUT),
        ({"status": 504, "code": "HTTP_504"}, health.TIMEOUT),
        ({"status": 503, "code": "HTTP_503"}, health.SERVER_ERROR),
        ({"status": 400, "code": "HTTP_400"}, health.CLIENT_ERROR),
        ({"status": 429, "category": health.BOT_WALL}, health.BOT_WALL),
    ],
)
def test_classify_provider_error(kwargs, expected):
    assert health.classify_provider_error(sp.ProviderError("upstream failed", **kwargs)) == expected
    assert health.classify_provider_error(RuntimeError("plain")) == health.UNKNOWN


def test_cooldown_defaults_retry_after_priority_and_caps(monkeypatch):
    plain = sp.ProviderError("failed", status=429, code="HTTP_429")
    assert health.cooldown_seconds_for(plain) == 60.0
    assert health.cooldown_seconds_for(sp.ProviderError("failed", status=402), health.QUOTA) == 21600.0
    assert health.cooldown_seconds_for(sp.ProviderError("failed", status=401), health.AUTH) == 900.0
    assert health.cooldown_seconds_for(sp.ProviderError("failed", status=400), health.CLIENT_ERROR) == 0.0
    limited = sp.ProviderError("failed", status=429, retry_after=17)
    assert health.cooldown_seconds_for(limited) == 17.0
    zero = sp.ProviderError("failed", status=429, retry_after=0)
    assert health.cooldown_seconds_for(zero) == 1.0
    monkeypatch.setenv("SMART3W_PROVIDER_COOLDOWN_MAX", "10")
    assert health.cooldown_seconds_for(limited) == 10.0
    assert health.cooldown_seconds_for(plain) == 10.0
    monkeypatch.setenv("SMART3W_PROVIDER_COOLDOWN_MAX", "9999999")
    huge = sp.ProviderError("failed", status=429, retry_after=9999999)
    assert health.cooldown_seconds_for(huge) == 7 * 86400.0
    monkeypatch.setenv("SMART3W_PROVIDER_COOLDOWN_MAX", "bad")
    assert health.cooldown_seconds_for(plain) == 60.0


def test_fingerprint_is_deterministic_scoped_and_not_reversible():
    first = health.key_fingerprint("deepseek", "sk-secret-value")
    assert first == health.key_fingerprint("deepseek", "sk-secret-value")
    assert len(first) == 16 and "sk-secret" not in first
    assert first != health.key_fingerprint("tavily", "sk-secret-value")
    assert first != health.key_fingerprint("deepseek", "sk-other-value")


def test_store_cooldowns_are_isolated_per_key_and_preferred_key_first():
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(clock=clock)
    ids = [health.key_fingerprint("deepseek", key) for key in ("key-a", "key-b", "key-c")]
    assert store.status("deepseek", ids)["state"] == "ok"
    store.record_success("deepseek", ids[2])
    assert store.candidate_keys("deepseek", ids) == [ids[2], ids[0], ids[1]]
    info = store.record_failure("deepseek", ids[0], sp.ProviderError("failed", status=429, retry_after=30))
    assert info["category"] == health.RATE_LIMIT and info["cooldown_until"] == 1030.0
    assert store.candidate_keys("deepseek", ids) == [ids[2], ids[1]]
    store.record_failure("deepseek", ids[1], sp.ProviderError("failed", status=401))
    assert store.candidate_keys("deepseek", ids) == [ids[2]]
    store.record_failure("deepseek", ids[2], sp.ProviderError("failed", status=402))
    assert store.candidate_keys("deepseek", ids) == []
    summary = store.cooling_summary("deepseek", ids)
    assert summary["category"] == health.RATE_LIMIT and summary["retry_after_seconds"] == 30.0
    snapshot = store.status("deepseek", ids)
    assert snapshot["state"] == "cooling" and snapshot["ready_keys"] == 0 and snapshot["cooling_keys"] == 3
    clock.now = 1031.0
    assert store.candidate_keys("deepseek", ids) == [ids[0]]
    assert store.cooling_summary("deepseek", ids) is None
    assert store.status("deepseek", ids)["state"] == "degraded"
    clock.now = 1901.0
    assert store.candidate_keys("deepseek", ids) == [ids[0], ids[1]]
    store.record_success("deepseek", ids[0])
    assert store.cooldown_info("deepseek", ids[0]) is None
    assert store.status("deepseek", ids)["keys"][0].get("consecutive_failures", 0) == 0


def test_store_persists_safe_state_across_restart_and_expiry(tmp_path):
    path = tmp_path / "health" / "state.json"
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(str(path), clock=clock)
    key_id = health.key_fingerprint("deepseek", "sk-plain-secret")
    store.record_success("deepseek", key_id)
    raw_first = path.read_text(encoding="utf-8")
    assert "last_success_at" in json.loads(raw_first)["providers"]["deepseek"][key_id]
    error = sp.ProviderError("upstream failed", status=500, provider_message="internal secret sk-plain-secret")
    store.record_failure("deepseek", key_id, error)
    # 第二次变更先追加到 journal；快照与日志都不得泄露异常原文或密钥。
    for state_file in path.parent.glob("state.json*"):
        raw = state_file.read_text(encoding="utf-8")
        assert "sk-plain-secret" not in raw and "internal secret" not in raw
    assert not list(path.parent.glob("*.tmp"))
    clock.now = 1010.0
    reloaded = health.ProviderHealthStore(str(path), clock=clock)
    info = reloaded.cooldown_info("deepseek", key_id)
    assert info["category"] == health.SERVER_ERROR and info["retry_after_seconds"] == 20.0
    state = reloaded.status("deepseek", [key_id])
    assert state["state"] == "cooling" and state["keys"][0]["last_success_at"].startswith("1970-01-01T00:16:40")
    clock.now = 1031.0
    assert reloaded.cooldown_info("deepseek", key_id) is None
    reloaded.record_failure("deepseek", key_id, sp.ProviderError("bad request", status=400))
    reloaded.close()
    entry = json.loads(path.read_text(encoding="utf-8"))["providers"]["deepseek"][key_id]
    assert "cooldown_until" not in entry and "category" not in entry and entry["consecutive_failures"] == 2


def test_store_ignores_corrupt_or_oversized_state_and_survives_unwritable_file(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert health.ProviderHealthStore(str(bad)).status("deepseek")["state"] == "not_configured"
    huge = tmp_path / "huge.json"
    huge.write_text("x" * (health.MAX_STATE_FILE_BYTES + 1), encoding="utf-8")
    assert health.ProviderHealthStore(str(huge)).status("deepseek")["state"] == "not_configured"
    store = health.ProviderHealthStore(str(tmp_path), clock=_Clock(1000.0))
    key_id = health.key_fingerprint("deepseek", "secret")
    store.record_failure("deepseek", key_id, sp.ProviderError("failed", status=429))
    assert store.cooldown_info("deepseek", key_id)["category"] == health.RATE_LIMIT
    assert not list(tmp_path.parent.glob(".??.tmp"))


def test_default_store_reloads_when_environment_path_changes(tmp_path, monkeypatch):
    first_path = tmp_path / "first.json"
    second_path = tmp_path / "second.json"
    monkeypatch.setenv("SMART3W_PROVIDER_HEALTH_FILE", str(first_path))
    first = health.get_provider_health_store()
    assert health.get_provider_health_store() is first
    first.record_success("deepseek", health.key_fingerprint("deepseek", "secret"))
    assert first_path.is_file()
    monkeypatch.setenv("SMART3W_PROVIDER_HEALTH_FILE", str(second_path))
    second = health.get_provider_health_store()
    assert second is not first and second.path == str(second_path)
    monkeypatch.setenv("SMART3W_PROVIDER_HEALTH_FILE", "")
    assert health.get_provider_health_store().path == ""
    health.reset_provider_health()
    assert health.get_provider_health_store() is not first


def test_api_keys_plural_priority_separators_dedupe_and_singular_fallback(monkeypatch):
    provider = sp.PROVIDERS["deepseek"]
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "singular-k")
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", " first-k, second-k;first-k\nthird-k ")
    assert provider.api_keys() == ["first-k", "second-k", "third-k", "singular-k"]
    assert provider.api_key() == "first-k"
    status = provider.status()
    assert status["key_count"] == 4 and status["multi_key_env"][0] == "SMART3W_DEEPSEEK_API_KEYS"
    monkeypatch.delenv("SMART3W_DEEPSEEK_API_KEYS")
    assert provider.api_keys() == ["singular-k"]
    monkeypatch.delenv("SMART3W_DEEPSEEK_API_KEY")
    assert provider.api_keys() == [] and provider.available() is False
    for name, plural in (("tavily", "SMART3W_TAVILY_API_KEYS"), ("brave", "SMART3W_BRAVE_API_KEYS")):
        monkeypatch.setenv(plural, "p1,p2")
        assert sp.PROVIDERS[name].api_keys() == ["p1", "p2"]


class _ErrorResponse:
    def __init__(self, status, payload, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}

    def iter_bytes(self):
        yield from self._payload


class _Stream:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self._response

    def __exit__(self, *exc_info):
        return False


def _install_error_response(monkeypatch, response):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def stream(self, *args, **kwargs):
            return _Stream(response)

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)


def test_request_json_extracts_structured_error_and_retry_after(monkeypatch):
    payload = json.dumps(
        {"error": {"code": "Rate_Limit_Exceeded", "message": "Too many requests for this key"}}
    ).encode()
    _install_error_response(monkeypatch, _ErrorResponse(429, [payload], {"retry-after": "17"}))
    with pytest.raises(sp.ProviderError) as excinfo:
        sp._request_json("POST", "https://api.example.com/search", headers={"Authorization": "Bearer secret-key"})
    error = excinfo.value
    assert error.status == 429 and error.retry_after == 17.0
    assert error.provider_code == "rate_limit_exceeded"
    assert error.provider_message == "Too many requests for this key"
    assert "Too many requests" not in str(error) and "secret-key" not in str(error)
    assert error.retryable is True
    assert health.classify_provider_error(error) == health.RATE_LIMIT


def test_request_json_error_body_is_bounded(monkeypatch):
    chunks = [b"x" * 10000 for _ in range(10)]
    _install_error_response(monkeypatch, _ErrorResponse(502, chunks, {"retry-after": "not-a-date"}))
    with pytest.raises(sp.ProviderError) as excinfo:
        sp._request_json("GET", "https://api.example.com/search")
    error = excinfo.value
    assert error.status == 502 and error.provider_message == "x" * 300
    assert error.retry_after is None and error.retryable is True
    assert health.classify_provider_error(error) == health.SERVER_ERROR


def test_doctor_exposes_provider_health_without_key_values(monkeypatch):
    import smart3w_mcp_tools.doctor as doctor_mod

    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", "doctor-secret-one,doctor-secret-two")
    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: "dependency report\n")
    out = doctor_mod.smart3w_doctor(False)
    assert out["success"] is True and out["output"] == "dependency report"
    providers = {item["name"]: item for item in out["providers"]}
    assert set(providers) == {"deepseek", "tavily", "brave", "exa", "firecrawl", "yuanbao", "doubao", "anysearch"}
    assert providers["deepseek"]["key_count"] == 2
    assert providers["deepseek"]["health"]["state"] == "ok"
    # Tavily 支持匿名免 Key 档：无密钥时健康状态为 ok（匿名指纹可用），不再标成未配置。
    assert providers["tavily"]["health"]["state"] == "ok"
    assert providers["brave"]["health"]["state"] == "not_configured"
    serialized = json.dumps(out, ensure_ascii=False)
    assert "doctor-secret-one" not in serialized and "doctor-secret-two" not in serialized


@pytest.mark.parametrize(
    ("error_kwargs", "expected_category"),
    [
        ({"code": "HTTP_429", "status": 429, "retryable": True, "retry_after": 30}, health.RATE_LIMIT),
        (
            {"code": "HTTP_402", "status": 402, "retryable": False, "provider_message": "insufficient balance"},
            health.QUOTA,
        ),
        ({"code": "HTTP_401", "status": 401, "retryable": False}, health.AUTH),
        (
            {
                "code": "HTTP_403",
                "status": 403,
                "retryable": False,
                "provider_message": "Cloudflare challenge required",
            },
            health.BOT_WALL,
        ),
    ],
)
def test_external_search_rotates_keys_on_key_scoped_failure(monkeypatch, error_kwargs, expected_category):
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", "secret-a,secret-b")
    store = health.ProviderHealthStore(clock=_Clock(1000.0))
    used = []

    def fake_request(method, url, **kwargs):
        key = kwargs["headers"]["Authorization"].removeprefix("Bearer ")
        used.append(key)
        if key == "secret-a":
            raise sp.ProviderError("upstream failed", **error_kwargs)
        return 200, {"results": [{"title": "ok", "url": "https://example.com/a", "snippet": "ok"}]}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    rows = sp.search_external("deepseek", "query", parse_query("query"), 5, "en", "", False, health=store)
    assert [row["url"] for row in rows] == ["https://example.com/a"]
    assert used == ["secret-a", "secret-b"]
    first_id = health.key_fingerprint("deepseek", "secret-a")
    second_id = health.key_fingerprint("deepseek", "secret-b")
    snapshot = store.status("deepseek", [first_id, second_id])
    assert snapshot["state"] == "degraded" and snapshot["ready_keys"] == 1 and snapshot["cooling_keys"] == 1
    assert snapshot["keys"][0]["status"] == "cooling" and snapshot["keys"][0]["category"] == expected_category
    assert snapshot["keys"][1]["status"] == "ready"
    assert store.candidate_keys("deepseek", [first_id, second_id]) == [second_id]
    assert "secret-a" not in json.dumps(snapshot) and "Cloudflare" not in json.dumps(snapshot)


def test_all_keys_cooling_skips_network_then_recovers_after_cooldown(monkeypatch):
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", "secret-a,secret-b")
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(clock=clock)
    used = []
    succeed = False

    def fake_request(method, url, **kwargs):
        used.append(kwargs["headers"]["Authorization"].removeprefix("Bearer "))
        if not succeed:
            raise sp.ProviderError("bad key", code="HTTP_401", status=401, retryable=False)
        return 200, {"results": [{"title": "ok", "url": "https://example.com/a", "snippet": "ok"}]}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    args = ("deepseek", "query", parse_query("query"), 5, "en", "", False)
    with pytest.raises(sp.ProviderError) as first:
        sp.search_external(*args, health=store)
    assert first.value.code == "HTTP_401" and first.value.status == 401
    assert first.value.category == health.AUTH and first.value.health["cooldown_seconds"] == 900.0
    assert used == ["secret-a", "secret-b"]
    clock.now = 1010.0
    with pytest.raises(sp.ProviderError) as cooling:
        sp.search_external(*args, health=store)
    assert cooling.value.code == "PROVIDER_COOLDOWN" and cooling.value.status == 0
    assert cooling.value.category == health.AUTH and cooling.value.retryable is True
    assert cooling.value.health["cooldown_seconds"] == 890.0
    assert used == ["secret-a", "secret-b"]
    assert all(item["category"] == "auth" for item in store.status("deepseek")["keys"])
    clock.now = 1901.0
    succeed = True
    rows = sp.search_external(*args, health=store)
    assert len(rows) == 1 and len(used) == 3
    assert store.status("deepseek")["state"] == "ok"


def test_server_error_cools_only_used_key_and_next_request_uses_next_key(monkeypatch):
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", "secret-a,secret-b")
    store = health.ProviderHealthStore(clock=_Clock(1000.0))
    used = []

    def fake_request(method, url, **kwargs):
        used.append(kwargs["headers"]["Authorization"].removeprefix("Bearer "))
        if used == ["secret-a"]:
            raise sp.ProviderError("upstream unavailable", code="HTTP_503", status=503, retryable=True)
        return 200, {"results": [{"title": "ok", "url": "https://example.com/b", "snippet": "ok"}]}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    args = ("deepseek", "query", parse_query("query"), 5, "en", "", False)
    with pytest.raises(sp.ProviderError) as failed:
        sp.search_external(*args, health=store)
    assert failed.value.category == health.SERVER_ERROR and failed.value.retry_after is None
    assert failed.value.health["cooldown_seconds"] == 30.0
    assert used == ["secret-a"]
    ids = [health.key_fingerprint("deepseek", k) for k in ("secret-a", "secret-b")]
    assert store.status("deepseek", ids)["state"] == "degraded"
    rows = sp.search_external(*args, health=store)
    assert used == ["secret-a", "secret-b"] and rows[0]["url"] == "https://example.com/b"
    assert store.candidate_keys("deepseek", [ids[1], ids[0]])[0] == ids[1]
    assert store.status("deepseek", ids)["ready_keys"] == 1


def _fake_searxng_success(*args, **kwargs):
    return {"success": True, "results": [{"title": "t", "url": "https://example.com/a", "snippet": "s"}]}


def test_core_rotates_tavily_keys_then_falls_back_and_reports_sanitized_failures(monkeypatch):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["tavily", "searxng"], []))
    monkeypatch.setattr(core, "_search_searxng", _fake_searxng_success)
    monkeypatch.setenv("SMART3W_TAVILY_API_KEYS", "tav-secret-one,tav-secret-two")
    used = []

    def fake_request(method, url, **kwargs):
        used.append(kwargs["headers"]["Authorization"].removeprefix("Bearer "))
        raise sp.ProviderError(
            "upstream failed",
            code="HTTP_429",
            status=429,
            retryable=True,
            retry_after=7,
            provider_code="rate_limit_exceeded",
        )

    monkeypatch.setattr(sp, "_request_json", fake_request)
    first = core.search_web("query", provider="tavily", count=5)
    assert first["success"] is True and first["provider"] == "searxng"
    assert used == ["tav-secret-one", "tav-secret-two"]
    failure = first["provider_failures"][0]
    assert failure["provider"] == "tavily" and failure["category"] == health.RATE_LIMIT
    assert failure["retryable"] is True and failure["status"] == 429
    assert failure["error_code"] == "HTTP_429" and failure["retry_after_seconds"] == 7.0
    assert "tav-secret-one" not in json.dumps(first, ensure_ascii=False)
    second = core.search_web("query", provider="tavily", count=5)
    assert second["success"] is True and second["provider"] == "searxng"
    assert used == ["tav-secret-one", "tav-secret-two"]
    second_failure = second["provider_failures"][0]
    assert second_failure["provider"] == "tavily" and second_failure["category"] == health.RATE_LIMIT
    assert second_failure["error_code"] == "PROVIDER_COOLDOWN" and second_failure["retryable"] is True
    assert 0 < second_failure["retry_after_seconds"] <= 7.0


@pytest.mark.parametrize(
    ("error_kwargs", "expected_category"),
    [
        ({"status": 402, "provider_message": "insufficient balance", "retryable": False}, health.QUOTA),
        ({"status": 403, "provider_message": "Cloudflare challenge required", "retryable": False}, health.BOT_WALL),
        ({"code": "RESPONSE_TOO_LARGE", "retryable": False}, health.INVALID_RESPONSE),
    ],
)
def test_core_falls_back_for_quota_bot_wall_and_invalid_response(monkeypatch, error_kwargs, expected_category):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["tavily", "searxng"], []))
    monkeypatch.setattr(core, "_search_searxng", _fake_searxng_success)
    monkeypatch.setattr(
        core,
        "search_external",
        lambda *args, **kwargs: (_ for _ in ()).throw(sp.ProviderError("upstream failed", **error_kwargs)),
    )
    out = core.search_web("query", provider="tavily")
    assert out["success"] is True and out["provider"] == "searxng"
    failure = out["provider_failures"][0]
    assert failure["provider"] == "tavily" and failure["category"] == expected_category
    assert "provider_failures" not in out["results"][0]
