"""doctor 文本诊断导出与脱敏测试（离线，全部外部观测均 monkeypatch）。"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

import pytest

import smart3w_diagnostics as diag
import smart3w_quota_ledger
import smart3w_rust
from smart3w_mcp_tools import doctor as doctor_mod
from smart3w_redact import REDACTED
from smart3w_version import __version__


def _fake_providers() -> list[dict[str, Any]]:
    return [
        {
            "name": "deepseek",
            "available": True,
            "keyless": False,
            "access_modes": ["api_key"],
            "key_env": ["DEEPSEEK_API_KEY"],
            "multi_key_env": ["DEEPSEEK_API_KEYS"],
            "key_count": 1,
            "base_url": "https://api.deepseek.com",
            "health": {
                "provider": "deepseek",
                "state": "cooling",
                "configured_keys": 1,
                "ready_keys": 0,
                "cooling_keys": 1,
                "keys": [
                    {
                        "key_id": "fp-abc123",
                        "status": "cooling",
                        "category": "rate_limit",
                        "retry_after_seconds": 30,
                        "consecutive_failures": 2,
                        "last_failure_at": "2026-12-27T00:00:00Z",
                        "last_success_at": "2026-12-26T00:00:00Z",
                    }
                ],
            },
        },
        {
            "name": "tavily",
            "available": True,
            "keyless": True,
            "access_modes": ["anonymous", "api_key"],
            "key_env": ["TAVILY_API_KEY"],
            "multi_key_env": ["TAVILY_API_KEYS"],
            "key_count": 0,
            "base_url": "https://api.tavily.com",
            "health": {
                "provider": "tavily",
                "state": "ok",
                "configured_keys": 0,
                "ready_keys": 0,
                "cooling_keys": 0,
                "keys": [],
            },
        },
    ]


def _fake_cache() -> dict[str, Any]:
    return {
        "started_at": "2026-12-27T00:00:00Z",
        "events": {"fetch_request": 2},
        "rates": {},
        "persistent_cache_enabled": False,
    }


def _fake_quota() -> dict[str, Any]:
    return {
        "readable": True,
        "estimate_only": True,
        "official": False,
        "source": "local_ledger",
        "notice": "local estimate only",
        "items": [
            {
                "provider": "deepseek",
                "label": "DeepSeek",
                "used": 1,
                "limit": 100,
                "remaining": 99,
                "unit": "requests",
                "period": "day",
                "over_limit": False,
                "next_reset_local": "2026-12-28T00:00:00+08:00",
            }
        ],
    }


class _FakeCache:
    @classmethod
    def from_env(cls, **kwargs: object) -> None:
        return None


def _patch_doctor_subsystems(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: "dependency report\n")
    monkeypatch.setattr(doctor_mod.srv, "provider_health_status", _fake_providers)
    monkeypatch.setattr(doctor_mod.srv, "PersistentFetchCache", _FakeCache)
    monkeypatch.setattr(doctor_mod.srv, "get_runtime_setting", lambda key, default: default)
    monkeypatch.setattr("smart3w_cache_metrics.snapshot", lambda store: _fake_cache())
    monkeypatch.setattr(
        smart3w_rust, "doctor", lambda: {"available": True, "mode": "bundled", "path": "C:/smart3w/rust.exe"}
    )
    monkeypatch.setattr(smart3w_quota_ledger, "local_quota_state", lambda **kwargs: _fake_quota())


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "Users" / "alice"
    data = home / ".smart3w"
    data.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SMART3W_HOME", str(data))
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(data / "provider_config.json"))
    monkeypatch.setenv("SMART3W_JOB_STATE", str(data / "jobs.json"))
    monkeypatch.delenv("SMART3W_PROVIDER_HEALTH_FILE", raising=False)
    return home


def test_doctor_default_json_no_regression(isolated_env, monkeypatch):
    _patch_doctor_subsystems(monkeypatch)
    out = doctor_mod.smart3w_doctor()
    assert set(out) == {"success", "output", "providers", "cache", "rust", "activity"}
    assert out["activity"]["enabled"] is True
    assert set(out["activity"]) >= {"storedCount", "droppedCount", "totals", "recent"}
    assert out["success"] is True
    assert out["output"] == "dependency report"
    assert out["providers"] == _fake_providers()
    assert out["cache"] == _fake_cache()
    assert out["rust"] == {"available": True, "mode": "bundled", "path": "C:/smart3w/rust.exe"}
    assert "format" not in out
    assert "diagnostics" not in out
    assert "search" not in out


def test_doctor_json_check_search_keeps_existing_shape(isolated_env, monkeypatch):
    _patch_doctor_subsystems(monkeypatch)
    monkeypatch.setattr(
        doctor_mod,
        "_check_search_health",
        lambda: {"status": "ok", "success": True, "instance": "https://searx.example", "result_count": 3},
    )
    out = doctor_mod.smart3w_doctor(check_search=True)
    assert out["success"] is True
    assert out["search"] == {
        "status": "ok",
        "success": True,
        "instance": "https://searx.example",
        "result_count": 3,
    }
    assert "format" not in out


def test_doctor_text_structure(isolated_env, monkeypatch):
    _patch_doctor_subsystems(monkeypatch)
    out = doctor_mod.smart3w_doctor(format="text")
    assert set(out) == {"success", "format", "diagnostics"}
    assert out["success"] is True
    assert out["format"] == "text"
    text = out["diagnostics"]
    assert isinstance(text, str)
    for needle in (
        "Smart3W diagnostics",
        f"smart3wVersion: {__version__}",
        "python: ",
        "platform: ",
        "config:",
        "paths:",
        "providers:",
        "cache:",
        "quota:",
        "search:",
        "rust:",
        "skipped (check_search=false)",
        "keyConfigured=yes",
        "keyCount=1",
        "DEEPSEEK_API_KEY",
        "state=cooling",
        "category=rate_limit",
        "consecutiveFailures=2",
        "retryAfterSeconds=30",
        "coolingKeys=1",
        "coolingProviders=1",
        "total=2 keyConfigured=1",
        "persistentCacheEnabled: no",
        "fetch_request",
        "provider=deepseek",
        "used=1",
        "limit=100",
        "remaining=99",
        "available: yes",
        "<config>",
        "<data>",
    ):
        assert needle in text, needle
    assert "alice" not in text
    assert "dependency report" not in text


@pytest.mark.parametrize("bad_format", ["xml", "TEXT", "", None, 1, True, ["json"]])
def test_doctor_invalid_format(isolated_env, monkeypatch, bad_format):
    calls: list[object] = []

    def _record_fetch(args: object) -> str:
        calls.append(args)
        return "x"

    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", _record_fetch)
    out = doctor_mod.smart3w_doctor(format=bad_format)
    assert out["success"] is False
    assert out["error_code"] == "INVALID_ARGUMENT"
    assert "format" in str(out["error"])
    assert calls == []


def test_doctor_check_search_bool_validation(isolated_env, monkeypatch):
    calls: list[object] = []

    def _record_fetch(args: object) -> str:
        calls.append(args)
        return "x"

    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", _record_fetch)
    bad_values: list[Any] = ["yes", 1, None, 0]
    for bad in bad_values:
        out = doctor_mod.smart3w_doctor(check_search=bad, format="text")
        assert out["success"] is False
        assert out["error_code"] == "INVALID_ARGUMENT"
        assert "check_search" in str(out["error"])
    assert calls == []


def test_path_redaction_hides_username(isolated_env):
    home = isolated_env
    red = diag.redact_path(str(home / "notes" / "a.txt"))
    assert "alice" not in red
    assert red.startswith("~")
    assert diag.redact_path(str(home / ".smart3w")) == "<data>"
    assert diag.redact_path(str(home / ".smart3w" / "provider_config.json")) == "<config>"
    ledger = diag.redact_path(str(home / ".smart3w" / "provider_usage_ledger.json"))
    assert ledger == "<data>" + os.sep + "provider_usage_ledger.json"
    other = "C:\\Users\\bob\\secret\\file.txt"
    assert "bob" not in diag.redact_path(other)
    posix = "/home/carol/private/x"
    assert "carol" not in diag.redact_path(posix)


def test_sentinel_secrets_never_leak(isolated_env, monkeypatch):
    sentinel = "sentinel-pw-9f8e7d6c5b4a"
    api_sentinel = "sentinel-api-8a7b6c5d4e3f"
    second = "second-sentinel-1234567890"
    monkeypatch.setenv("SMART3W_PROXY_PASSWORD", sentinel)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", f"{api_sentinel},{second}")
    config: dict[str, Any] = {
        "version": 1,
        "order": None,
        "free_order": None,
        "disabled": [],
        "default_provider": None,
        "keys": {"deepseek": [api_sentinel]},
        "searxng_instance": f"https://searx:{sentinel}@searx.example/search",
        "runtime": {},
    }
    cfg_path = isolated_env / ".smart3w" / "provider_config.json"
    cfg_path.write_text(json.dumps(config), encoding="utf-8")
    providers = _fake_providers()
    providers[0]["base_url"] = f"https://user:{sentinel}@api.example/v1?api_key={api_sentinel}"
    providers[0]["health"]["keys"][0]["category"] = f"error with {api_sentinel}"
    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: "dependency report\n")
    monkeypatch.setattr(doctor_mod.srv, "provider_health_status", lambda: providers)
    monkeypatch.setattr(doctor_mod.srv, "PersistentFetchCache", _FakeCache)
    monkeypatch.setattr(doctor_mod.srv, "get_runtime_setting", lambda key, default: default)
    monkeypatch.setattr(
        "smart3w_cache_metrics.snapshot",
        lambda store: {
            "started_at": "2026-12-27T00:00:00Z",
            "events": {"fetch_request": 1},
            "rates": {},
            "persistent_cache_enabled": False,
            "store_error": f"boom {sentinel}",
        },
    )
    monkeypatch.setattr(
        doctor_mod,
        "_check_search_health",
        lambda: {
            "status": "error",
            "success": False,
            "instance": f"https://u:{sentinel}@searx.example",
            "error": f"Authorization: Bearer {api_sentinel} {sentinel}",
        },
    )
    monkeypatch.setattr(
        smart3w_rust,
        "doctor",
        lambda: {
            "available": False,
            "error": f"failed with {sentinel}",
            "path": str(isolated_env / "rust" / "bin.exe"),
        },
    )
    out = doctor_mod.smart3w_doctor(check_search=True, format="text")
    assert out["success"] is True
    text = str(out["diagnostics"])
    for secret in (sentinel, api_sentinel, second):
        assert secret not in text
    assert REDACTED in text
    assert "SMART3W_DEEPSEEK_API_KEYS=" not in text
    assert "alice" not in text


def test_sub_observation_failures_do_not_break_doctor(isolated_env, monkeypatch):
    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: "dependency report\n")

    def _boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("boom-sentinel-123456")

    monkeypatch.setattr(doctor_mod.srv, "provider_health_status", _boom)

    class _BoomCache:
        @classmethod
        def from_env(cls, **kwargs: object) -> None:
            raise OSError("cache-boom")

    monkeypatch.setattr(doctor_mod.srv, "PersistentFetchCache", _BoomCache)
    monkeypatch.setattr(doctor_mod.srv, "get_runtime_setting", lambda key, default: default)

    def _rust_boom() -> object:
        raise RuntimeError("rust-boom")

    monkeypatch.setattr(smart3w_rust, "doctor", _rust_boom)

    def _quota_boom(**kwargs: object) -> object:
        raise RuntimeError("quota-boom")

    monkeypatch.setattr(smart3w_quota_ledger, "local_quota_state", _quota_boom)
    out_json = doctor_mod.smart3w_doctor()
    assert out_json["success"] is True
    assert out_json["providers"] == {"error": "RuntimeError"}
    assert out_json["cache"] == {"error": "OSError"}
    rust_json = out_json["rust"]
    assert isinstance(rust_json, dict)
    assert rust_json["available"] is False
    text_out = doctor_mod.smart3w_doctor(format="text")
    assert text_out["success"] is True
    assert text_out["format"] == "text"
    text = str(text_out["diagnostics"])
    assert "unavailable (errorType: RuntimeError)" in text
    assert "unavailable (errorType: OSError)" in text
    assert "quota:" in text
    assert "rust:" in text
    assert "cache:" in text


def test_unreadable_quota_only_reports_error_type(isolated_env, monkeypatch):
    _patch_doctor_subsystems(monkeypatch)
    monkeypatch.setattr(
        smart3w_quota_ledger,
        "local_quota_state",
        lambda **kwargs: {"readable": False, "error": f"permission denied for {isolated_env}\\ledger.json"},
    )
    out = doctor_mod.smart3w_doctor(format="text")
    text = str(out["diagnostics"])
    assert "readable: no" in text
    assert "ledger_unreadable" in text
    assert "permission denied" not in text
    assert "alice" not in text


def test_corrupt_config_reports_error_type_without_raw_content(isolated_env, monkeypatch):
    _patch_doctor_subsystems(monkeypatch)
    cfg = isolated_env / ".smart3w" / "provider_config.json"
    cfg.write_text("{not json sentinel-config-secret-1234567890", encoding="utf-8")
    out = doctor_mod.smart3w_doctor(format="text")
    text = str(out["diagnostics"])
    assert "readable: no" in text
    assert "errorType: ProviderConfigError" in text
    assert "sentinel-config-secret-1234567890" not in text
    assert "{not json" not in text


def test_text_check_search_flag_and_no_network_when_disabled(isolated_env, monkeypatch):
    _patch_doctor_subsystems(monkeypatch)
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def _unexpected(*args: object, **kwargs: object) -> object:
        calls.append((args, kwargs))
        raise AssertionError("network search should not run")

    monkeypatch.setattr(doctor_mod.srv, "search_web", _unexpected)
    out = doctor_mod.smart3w_doctor(format="text")
    assert calls == []
    assert "skipped (check_search=false)" in str(out["diagnostics"])

    def _record_search(*args: object, **kwargs: object) -> dict[str, Any]:
        calls.append((args, kwargs))
        return {
            "success": True,
            "instance": "https://searx.example",
            "result_count": 3,
            "unresponsive_engines": ["brave"],
        }

    monkeypatch.setattr(
        doctor_mod.srv,
        "search_web",
        _record_search,
    )
    out2 = doctor_mod.smart3w_doctor(check_search=True, format="text")
    diag_text = str(out2["diagnostics"])
    assert len(calls) == 1
    assert "status: degraded" in diag_text
    assert "resultCount: 3" in diag_text
    assert "unresponsiveEngines" in diag_text
    assert "brave" in diag_text


def test_export_diagnostics_standalone_with_facts(isolated_env, monkeypatch):
    monkeypatch.setattr(diag, "_collect_providers", lambda: _fake_providers())
    monkeypatch.setattr(diag, "_collect_cache", lambda: _fake_cache())
    monkeypatch.setattr(diag, "_collect_rust", lambda: {"available": False})
    monkeypatch.setattr(diag, "_collect_quota", lambda: _fake_quota())
    text = diag.export_diagnostics()
    assert "Smart3W diagnostics" in text
    assert "provider=deepseek" in text
    assert "used=1" in text
    assert "limit=100" in text
    assert "fetch_request" in text
    assert "skipped (check_search=false)" in text
    assert "alice" not in text
    built = diag.build_diagnostics_text(
        {"providers": _fake_providers(), "cache": _fake_cache(), "rust": {"available": False}}
    )
    assert "keyConfigured=yes" in built
    assert "skipped (check_search=false)" in built


def test_export_diagnostics_search_health_failure(isolated_env, monkeypatch):
    monkeypatch.setattr(diag, "_collect_providers", lambda: _fake_providers())
    monkeypatch.setattr(diag, "_collect_cache", lambda: _fake_cache())
    monkeypatch.setattr(diag, "_collect_rust", lambda: {"available": False})
    monkeypatch.setattr(diag, "_collect_quota", lambda: _fake_quota())

    def _boom() -> Mapping[str, Any]:
        raise RuntimeError("search-health-boom")

    text = diag.export_diagnostics(check_search=True, search_health=_boom)
    assert "status: error" in text
    assert "errorType: RuntimeError" in text
    assert "search-health-boom" not in text


def test_collect_diagnostics_handles_unexpected_provider_payload(isolated_env, monkeypatch):
    facts = {"providers": "garbage", "cache": 123, "quota": None, "rust": None}
    text = diag.export_diagnostics(facts=facts)
    assert "providers:" in text
    assert "unexpected_payload" in text
    assert "cache:" in text
    assert "quota:" in text
    assert "not collected" in text
