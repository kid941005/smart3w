from __future__ import annotations

import pytest

import smart3w_cache_metrics as metrics


@pytest.fixture(autouse=True)
def _reset_cache_metrics() -> None:
    metrics.reset_metrics()
    yield
    metrics.reset_metrics()


def test_record_event_validates_name_count_and_saturation() -> None:
    assert metrics.record_event("fetch_request") is True
    assert metrics.record_event("fetch_request", 2) is True
    assert metrics.record_event("Bad-Name") is False
    assert metrics.record_event("valid_name", 0) is False
    assert metrics.record_event("valid_name", True) is False  # type: ignore[arg-type]
    assert metrics.record_event("valid_name", "1") is False  # type: ignore[arg-type]
    assert metrics.events_snapshot()["fetch_request"] == 3
    assert metrics.record_event("fetch_request", 2**63) is True
    assert metrics.events_snapshot()["fetch_request"] == 2**63 - 1


def test_snapshot_rates_and_no_raw_content() -> None:
    for _ in range(10):
        metrics.record_event(metrics.EVENT_FETCH_REQUEST)
    for _ in range(2):
        metrics.record_event(metrics.EVENT_CACHE_LOOKUP)
        metrics.record_event(metrics.EVENT_MEMORY_HIT)
    metrics.record_event(metrics.EVENT_DISK_HIT)
    metrics.record_event(metrics.EVENT_COALESCED)
    metrics.record_event(metrics.EVENT_REVALIDATED)
    metrics.record_event(metrics.EVENT_NOT_MODIFIED_304)
    metrics.record_event(metrics.EVENT_CONDITIONAL_REQUEST, 2)
    metrics.record_event(metrics.EVENT_UPSTREAM_FETCH, 3)
    snap = metrics.snapshot()
    assert snap["persistent_cache_enabled"] is False
    assert "store" not in snap
    rates = snap["rates"]
    assert rates["cache_hit_rate"] == 0.5
    assert rates["fresh_hit_rate"] == 0.3
    assert rates["memory_hit_rate"] == 0.2
    assert rates["disk_hit_rate"] == 0.1
    assert rates["coalesced_rate"] == 0.1
    assert rates["revalidated_rate"] == 0.1
    assert rates["upstream_request_rate"] == 0.3
    assert rates["origin_body_rate"] == 0.2
    assert rates["not_modified_rate"] == 0.5
    assert set(snap["events"]) == {
        "fetch_request",
        "cache_lookup",
        "memory_hit",
        "disk_hit",
        "coalesced",
        "revalidated",
        "not_modified_304",
        "conditional_request",
        "upstream_fetch",
    }
    assert "https://" not in repr(snap)


def test_snapshot_without_denominators_is_none_not_zero_or_error() -> None:
    snap = metrics.snapshot()
    assert all(value is None for value in snap["rates"].values())


def test_snapshot_merges_store_stats_and_survives_store_failure() -> None:
    class FakeStore:
        def stats(self) -> dict[str, object]:
            return {"entries": 2, "lookup_hits": 4, "stores": 3}

    snap = metrics.snapshot(FakeStore())
    assert snap["persistent_cache_enabled"] is True
    assert snap["store"]["entries"] == 2

    class BrokenStore:
        def stats(self) -> dict[str, object]:
            raise PermissionError("secret path must not surface")

    broken = metrics.snapshot(BrokenStore())
    assert broken["persistent_cache_enabled"] is True
    assert broken["store_error"] == "PermissionError"
    assert "secret" not in repr(broken)
