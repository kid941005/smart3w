"""轻量缓存/抓取观测指标：进程内累计请求事件与命中率，可选合并持久缓存存储指标。

指标只包含计数与比例，不记录 URL、查询、正文或凭据。多 worker 时每个进程的进程内
命中/单飞指标相互独立；启用持久共享缓存后，磁盘存储计数由 smart3w_fetch_cache 跨进程累计。
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
MAX_EVENTS = 64
_EVENTS: dict[str, int] = {}
_LOCK = threading.Lock()
_STARTED_AT = time.time()

# 请求级事件（由 mcp_server 在抓取链路打点）
EVENT_FETCH_REQUEST = "fetch_request"
EVENT_CACHE_LOOKUP = "cache_lookup"
EVENT_MEMORY_HIT = "memory_hit"
EVENT_DISK_HIT = "disk_hit"
EVENT_REVALIDATED = "revalidated"
EVENT_COALESCED = "coalesced"
EVENT_CONDITIONAL_REQUEST = "conditional_request"
EVENT_UPSTREAM_FETCH = "upstream_fetch"
EVENT_NOT_MODIFIED_304 = "not_modified_304"


def record_event(event: str, count: int = 1) -> bool:
    """累计一个进程内事件；非法名称、非正整数或事件种类超限时忽略并返回 False。"""
    if not isinstance(event, str) or not EVENT_NAME_RE.match(event):
        return False
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        return False
    with _LOCK:
        if event not in _EVENTS and len(_EVENTS) >= MAX_EVENTS:
            return False
        _EVENTS[event] = min(_EVENTS.get(event, 0) + count, 2**63 - 1)
    return True


def reset_metrics() -> None:
    """清空进程内事件计数（测试或运维显式重置用）。"""
    global _STARTED_AT
    with _LOCK:
        _EVENTS.clear()
        _STARTED_AT = time.time()


def events_snapshot() -> dict[str, int]:
    """返回进程内事件计数的副本。"""
    with _LOCK:
        return dict(_EVENTS)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(min(1.0, max(0.0, numerator / denominator)), 4)


def _derive_rates(events: Mapping[str, int]) -> dict[str, float | None]:
    requests = int(events.get(EVENT_FETCH_REQUEST, 0))
    memory_hits = int(events.get(EVENT_MEMORY_HIT, 0))
    disk_hits = int(events.get(EVENT_DISK_HIT, 0))
    revalidated = int(events.get(EVENT_REVALIDATED, 0))
    coalesced = int(events.get(EVENT_COALESCED, 0))
    conditional = int(events.get(EVENT_CONDITIONAL_REQUEST, 0))
    upstream = int(events.get(EVENT_UPSTREAM_FETCH, 0))
    not_modified = int(events.get(EVENT_NOT_MODIFIED_304, 0))
    origin_body = max(0, upstream - not_modified)
    return {
        "cache_hit_rate": _rate(memory_hits + disk_hits + revalidated + coalesced, requests),
        "fresh_hit_rate": _rate(memory_hits + disk_hits, requests),
        "memory_hit_rate": _rate(memory_hits, requests),
        "disk_hit_rate": _rate(disk_hits, requests),
        "revalidated_rate": _rate(revalidated, requests),
        "coalesced_rate": _rate(coalesced, requests),
        "upstream_request_rate": _rate(upstream, requests),
        "origin_body_rate": _rate(origin_body, requests),
        "not_modified_rate": _rate(not_modified, conditional),
    }


def snapshot(store: Any = None) -> dict[str, Any]:
    """组装可 JSON 序列化的观测快照，兼容无持久缓存与存储异常。"""
    with _LOCK:
        events = dict(_EVENTS)
        started_at = _STARTED_AT
    result: dict[str, Any] = {
        "started_at": datetime.fromtimestamp(started_at, tz=timezone.utc).isoformat(),
        "events": events,
        "rates": _derive_rates(events),
        "persistent_cache_enabled": store is not None,
    }
    if store is not None:
        try:
            result["store"] = store.stats()
        except Exception as exc:  # noqa: BLE001 - 观测接口不能影响页面/doctor
            result["store_error"] = type(exc).__name__
    return result


__all__ = [
    "EVENT_CACHE_LOOKUP",
    "EVENT_COALESCED",
    "EVENT_CONDITIONAL_REQUEST",
    "EVENT_DISK_HIT",
    "EVENT_FETCH_REQUEST",
    "EVENT_MEMORY_HIT",
    "EVENT_NOT_MODIFIED_304",
    "EVENT_REVALIDATED",
    "EVENT_UPSTREAM_FETCH",
    "events_snapshot",
    "record_event",
    "reset_metrics",
    "snapshot",
]
