"""融合超时后的协作式取消：迟到工作线程不得再写额度、健康或活动状态。"""

from __future__ import annotations

import threading

import smart3w_fusion as fusion
import smart3w_provider_health as health
import smart3w_quota_ledger as ql
import smart3w_search_providers as sp
from smart3w_cancellation import attempt_cancellation, attempt_cancelled


def test_cancellation_scope_is_local_and_restores_outer_context():
    assert attempt_cancelled() is False
    with attempt_cancellation() as event:
        assert attempt_cancelled() is False
        event.set()
        assert attempt_cancelled() is True
    assert attempt_cancelled() is False


def test_timed_out_fusion_worker_cannot_write_quota_health_or_failure_state(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))
    store = health.ProviderHealthStore()
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    observed: dict[str, object] = {}

    def slow_provider(name: str):
        started.set()
        assert release.wait(timeout=3.0)
        try:
            observed["cancelled"] = attempt_cancelled()
            observed["quota_recorded"] = ql.record_quota_usage("yuanbao")
            store.record_success("yuanbao", "anon")
            observed["success_keys"] = list(store.status("yuanbao", ["anon"]).get("keys", []))
            observed["failure_info"] = store.record_failure(
                "yuanbao",
                "anon",
                sp.ProviderError("late timeout", code="PROVIDER_TIMEOUT", category="timeout"),
            )
            observed["failure_keys"] = list(store.status("yuanbao", ["anon"]).get("keys", []))
            return [{"title": "late", "url": "https://example.com/late"}]
        finally:
            finished.set()

    try:
        out = fusion.run_fusion(["slow"], slow_provider, mode="balanced", budget_seconds=0.15, count=3)
        assert started.wait(timeout=1.0)
        assert out["fusion"]["timed_out"] == ["slow"]
        assert out["success"] is False
    finally:
        release.set()
    assert finished.wait(timeout=2.0)

    assert observed["cancelled"] is True
    assert observed["quota_recorded"] is False
    for keys in (observed["success_keys"], observed["failure_keys"]):
        assert isinstance(keys, list) and len(keys) == 1
        entry = keys[0]
        assert "last_success_at" not in entry
        assert "last_failure_at" not in entry
        assert "consecutive_failures" not in entry
        assert "cooldown_until" not in entry
    failure_info = observed["failure_info"]
    assert isinstance(failure_info, dict) and failure_info.get("cancelled") is True
    state = ql.local_quota_state()
    for item in state["items"]:
        assert item["used"] == 0


def test_non_cancelled_fusion_worker_still_records_quota_and_health(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))
    store = health.ProviderHealthStore()

    def fast_provider(name: str):
        assert attempt_cancelled() is False
        assert ql.record_quota_usage("yuanbao") is True
        store.record_success("yuanbao", "anon")
        return [{"title": "ok", "url": "https://example.com/ok"}]

    out = fusion.run_fusion(["fast"], fast_provider, mode="balanced", budget_seconds=2.0, count=3)
    assert out["success"] is True
    assert out["fusion"]["timed_out"] == []
    keys = store.status("yuanbao", ["anon"]).get("keys", [])
    assert len(keys) == 1 and keys[0].get("last_success_at")
    state = ql.local_quota_state()
    used = {item["key"]: item["used"] for item in state["items"]}
    assert used["yuanbao"] == 1
