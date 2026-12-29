"""P3-2 脱敏回归：doctor JSON 对外错误与 resultMeta.failureReason 不泄露凭据。"""

from __future__ import annotations

import json
from typing import Any

import pytest

import smart3w_rust
from smart3w_mcp_tools import doctor as doctor_mod
from smart3w_redact import REDACTED
from smart3w_result_meta import RESULT_META_KEY, attach_result_meta, build_result_meta

ENV_SECRET = "env_secret_value_123456"
SHAPE_SECRET = "sk-fakep3shape00000001"
BEARER_SECRET = "fakebearersecretc25pvgbo"


class _FakeCache:
    @classmethod
    def from_env(cls, **kwargs: object) -> None:
        return None


def _dump(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _assert_no_secrets(payload: object) -> str:
    rendered = _dump(payload)
    for secret in (ENV_SECRET, SHAPE_SECRET, BEARER_SECRET):
        assert secret not in rendered
    return rendered


@pytest.fixture
def isolated_doctor_env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    home = tmp_path / "Users" / "alice"
    data = home / ".smart3w"
    data.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SMART3W_HOME", str(data))
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(data / "provider_config.json"))
    monkeypatch.setenv("SMART3W_JOB_STATE", str(data / "jobs.json"))
    monkeypatch.delenv("SMART3W_PROVIDER_HEALTH_FILE", raising=False)
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    return home


def _patch_doctor_subsystems(monkeypatch: pytest.MonkeyPatch, *, output: str = "dependency report\n") -> None:
    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: output)
    monkeypatch.setattr(
        doctor_mod.srv,
        "provider_health_status",
        lambda: [{"name": "deepseek", "available": True, "base_url": "https://api.deepseek.com"}],
    )
    monkeypatch.setattr(doctor_mod.srv, "PersistentFetchCache", _FakeCache)
    monkeypatch.setattr(doctor_mod.srv, "get_runtime_setting", lambda key, default: default)
    monkeypatch.setattr("smart3w_cache_metrics.snapshot", lambda store: {"persistent_cache_enabled": False})
    monkeypatch.setattr(smart3w_rust, "doctor", lambda: {"available": True, "mode": "bundled"})
    monkeypatch.setattr(doctor_mod, "effective_searxng_instance", lambda: "http://searx.example")


def test_doctor_json_fetch_error_is_redacted(isolated_doctor_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_doctor_subsystems(monkeypatch)

    def fail(args: list[str]) -> str:
        raise doctor_mod.srv.FetchError(
            f"probe failed Authorization: Bearer {BEARER_SECRET} key={SHAPE_SECRET} env={ENV_SECRET}"
        )

    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", fail)
    out = doctor_mod.smart3w_doctor()
    assert out["success"] is False
    assert out["error_code"] == "FETCH_FAILED"
    rendered = _assert_no_secrets(out)
    assert REDACTED in rendered


def test_doctor_json_success_output_and_subsystem_fields_are_redacted(
    isolated_doctor_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_doctor_subsystems(
        monkeypatch,
        output=(
            "dependency report\n"
            f"Authorization: Bearer {BEARER_SECRET}\n"
            f"SEARXNG_INSTANCE=https://user:{ENV_SECRET}@searx.example/\n"
            f"key={SHAPE_SECRET}\n"
        ),
    )
    monkeypatch.setattr(
        doctor_mod.srv,
        "provider_health_status",
        lambda: [
            {
                "name": "deepseek",
                "available": True,
                "base_url": f"https://user:{ENV_SECRET}@api.deepseek.com",
                "error": f"Authorization: Bearer {BEARER_SECRET}",
            }
        ],
    )
    monkeypatch.setattr(
        "smart3w_cache_metrics.snapshot",
        lambda store: {"persistent_cache_enabled": True, "error": f"cache failed token={ENV_SECRET}"},
    )
    monkeypatch.setattr(
        smart3w_rust,
        "doctor",
        lambda: {"available": False, "error": f"rust init failed key={SHAPE_SECRET} env={ENV_SECRET}"},
    )
    out = doctor_mod.smart3w_doctor()
    assert out["success"] is True
    assert "dependency report" in str(out["output"])
    providers = out["providers"]
    assert isinstance(providers, list) and providers[0]["name"] == "deepseek"
    assert providers[0]["available"] is True
    assert out["cache"]["persistent_cache_enabled"] is True
    assert out["rust"]["available"] is False
    rendered = _assert_no_secrets(out)
    assert REDACTED in rendered


def test_doctor_json_search_health_exception_is_redacted(
    isolated_doctor_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_doctor_subsystems(monkeypatch)

    def fail(*args: object, **kwargs: object) -> dict[str, Any]:
        raise RuntimeError(f"search failed Authorization: Bearer {BEARER_SECRET} key={SHAPE_SECRET} env={ENV_SECRET}")

    monkeypatch.setattr(doctor_mod.srv, "search_web", fail)
    out = doctor_mod.smart3w_doctor(check_search=True)
    search = out["search"]
    assert isinstance(search, dict)
    assert search["status"] == "error"
    assert search["success"] is False
    rendered = _assert_no_secrets(out)
    assert REDACTED in str(search["error"])
    assert REDACTED in rendered


def test_doctor_json_search_health_failure_error_is_redacted(
    isolated_doctor_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_doctor_subsystems(monkeypatch)
    monkeypatch.setattr(
        doctor_mod.srv,
        "search_web",
        lambda *a, **k: {
            "success": False,
            "instance": "http://searx.example",
            "error": f"upstream failed Authorization: Bearer {BEARER_SECRET} key={SHAPE_SECRET} env={ENV_SECRET}",
        },
    )
    out = doctor_mod.smart3w_doctor(check_search=True)
    search = out["search"]
    assert isinstance(search, dict)
    assert search["status"] == "error"
    assert search["success"] is False
    _assert_no_secrets(out)
    assert REDACTED in str(search["error"])


def test_doctor_json_rust_exception_is_redacted(isolated_doctor_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_doctor_subsystems(monkeypatch)

    def fail() -> dict[str, Any]:
        raise RuntimeError(f"rust failed key={SHAPE_SECRET} env={ENV_SECRET}")

    monkeypatch.setattr(smart3w_rust, "doctor", fail)
    out = doctor_mod.smart3w_doctor()
    assert out["success"] is True
    assert out["output"] == "dependency report"
    rust = out["rust"]
    assert isinstance(rust, dict)
    assert rust["available"] is False
    _assert_no_secrets(out)
    assert REDACTED in str(rust["error"])


def test_result_meta_redacts_failure_reason_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    meta = build_result_meta(
        {"success": False},
        failure_reason=f"provider failed Authorization: Bearer {BEARER_SECRET} key={SHAPE_SECRET} env={ENV_SECRET}",
    )
    reason = meta["failureReason"]
    assert isinstance(reason, str)
    _assert_no_secrets(meta)
    assert REDACTED in reason


def test_result_meta_redacts_result_failure_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    meta = build_result_meta(
        {
            "success": False,
            "failure_reason": f"failed with Authorization: Bearer {BEARER_SECRET} env={ENV_SECRET}",
        }
    )
    reason = meta["failureReason"]
    assert isinstance(reason, str)
    _assert_no_secrets(meta)
    assert REDACTED in reason


def test_result_meta_redacts_failure_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    meta = build_result_meta(
        {"success": False, "failure": {"category": f"rate_limit key={SHAPE_SECRET} env={ENV_SECRET}"}}
    )
    reason = meta["failureReason"]
    assert isinstance(reason, str)
    assert reason.startswith("rate_limit")
    _assert_no_secrets(meta)
    assert REDACTED in reason


def test_result_meta_redacts_error_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    meta = build_result_meta(
        {
            "success": False,
            "error": f"request failed Authorization: Bearer {BEARER_SECRET} key={SHAPE_SECRET} env={ENV_SECRET}",
        }
    )
    reason = meta["failureReason"]
    assert isinstance(reason, str)
    _assert_no_secrets(meta)
    assert REDACTED in reason


def test_result_meta_redacts_provider_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    meta = build_result_meta(
        {
            "success": False,
            "provider_failures": [
                {"provider": f"deepseek_{ENV_SECRET}", "category": f"rate_limit {ENV_SECRET}"},
                {"provider": "tavily", "error": f"{SHAPE_SECRET} invalid"},
                f"brave: failed Authorization: Bearer {BEARER_SECRET}",
            ],
        }
    )
    reason = meta["failureReason"]
    assert isinstance(reason, str)
    assert reason.count("; ") == 2
    _assert_no_secrets(meta)
    assert REDACTED in reason
    assert "tavily:" in reason


def test_result_meta_redacts_before_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    meta = build_result_meta({"success": False}, failure_reason="x" * 490 + " " + ENV_SECRET)
    reason = meta["failureReason"]
    assert isinstance(reason, str)
    assert len(reason) <= 500
    assert ENV_SECRET not in reason
    assert not reason.endswith("env_s")


def test_result_meta_preserves_success_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMART3W_TEST_API_KEY", ENV_SECRET)
    result: dict[str, Any] = {
        "success": True,
        "engine": "deepseek",
        "results": [{"title": "ok"}],
        "note": f"keep me {ENV_SECRET}",
    }
    meta = build_result_meta(result)
    assert meta["failureReason"] is None
    assert meta["degraded"] is False
    assert meta["resultCount"] == 1
    attached = attach_result_meta(result)
    assert attached["note"] == result["note"]
    assert attached[RESULT_META_KEY]["failureReason"] is None
    assert result == {
        "success": True,
        "engine": "deepseek",
        "results": [{"title": "ok"}],
        "note": f"keep me {ENV_SECRET}",
    }
