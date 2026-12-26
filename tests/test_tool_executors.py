"""有界 MCP 工具执行器：并发上限、lane 隔离、上下文与签名回归。"""
from __future__ import annotations

import asyncio
import contextvars
import inspect
import threading
import time

import pytest

from smart3w_executors import (
    CONTROL_LANE,
    DATA_LANE,
    LANE_MAX_WORKERS,
    ToolExecutor,
    get_executor,
    isolate_mcp_tool,
    lane_for_tool,
)


async def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("等待条件超时")
        await asyncio.sleep(0.005)


def test_tool_executor_bounds_active_workers_and_returns_results():
    executor = ToolExecutor("test-bounded", 2)
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    max_active = 0
    started = 0

    def work(index: int) -> int:
        nonlocal active, max_active, started
        with lock:
            active += 1
            started += 1
            max_active = max(max_active, active)
        release.wait(timeout=5)
        with lock:
            active -= 1
        return index * 2

    async def scenario() -> None:
        tasks = [asyncio.create_task(executor.run(work, i)) for i in range(7)]
        try:
            await _wait_until(lambda: started == 2)
            await asyncio.sleep(0.05)
            assert started == 2
            assert max_active == 2
            release.set()
            assert await asyncio.gather(*tasks) == [i * 2 for i in range(7)]
            assert max_active == 2
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        executor.shutdown()


def test_tool_executor_rejects_invalid_worker_counts():
    for value in (0, -1, True, 1.5, "2"):
        with pytest.raises(ValueError):
            ToolExecutor("bad", value)  # type: ignore[arg-type]


def test_tool_executor_propagates_contextvars_and_exceptions():
    marker = contextvars.ContextVar("tenant", default="missing")
    seen = {}

    def capture(value: int) -> int:
        seen["tenant"] = marker.get()
        marker.set("worker-mutated")
        if value < 0:
            raise ValueError("boom")
        return value + 1

    async def scenario() -> None:
        executor = ToolExecutor("test-context", 1)
        token = marker.set("tenant-a")
        try:
            assert await executor.run(capture, 1) == 2
            assert marker.get() == "tenant-a"
            assert seen["tenant"] == "tenant-a"
            with pytest.raises(ValueError, match="boom"):
                await executor.run(capture, -1)
            assert seen["tenant"] == "tenant-a"
        finally:
            marker.reset(token)
            executor.shutdown()

    asyncio.run(scenario())


def test_control_lane_remains_responsive_when_data_lane_saturated():
    data_executor = get_executor(DATA_LANE)
    release = threading.Event()
    lock = threading.Lock()
    started = 0
    data_capacity = LANE_MAX_WORKERS[DATA_LANE]

    def blocked_data() -> str:
        nonlocal started
        with lock:
            started += 1
        release.wait(timeout=5)
        return "data"

    def control_job() -> str:
        return "job-status"

    control_job.__name__ = "smart3w_job"
    control_wrapped = isolate_mcp_tool(control_job)
    data_wrapped = isolate_mcp_tool(lambda: "x")

    async def scenario() -> None:
        data_tasks = [
            asyncio.create_task(data_executor.run(blocked_data))
            for _ in range(data_capacity)
        ]
        try:
            await _wait_until(lambda: started == data_capacity)
            # 数据面全部线程被慢任务占满时，控制面 wrapper 仍必须在独立池里完成。
            result = await asyncio.wait_for(control_wrapped(), timeout=1.0)
            assert result == "job-status"
        finally:
            release.set()
            await asyncio.gather(*data_tasks)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
    assert lane_for_tool(control_job) == CONTROL_LANE
    assert lane_for_tool(data_wrapped) == DATA_LANE


def test_isolate_preserves_signature_doc_and_errors():
    def sample(query: str, count: int = 3) -> str:
        """sample doc"""
        if not query:
            raise ValueError("empty")
        return f"{query}:{count}"

    wrapped = isolate_mcp_tool(sample)
    assert inspect.iscoroutinefunction(wrapped)
    assert wrapped.__name__ == "sample"
    assert wrapped.__doc__ == "sample doc"
    assert str(inspect.signature(wrapped)) == str(inspect.signature(sample))

    async def scenario() -> None:
        assert await wrapped("abc") == "abc:3"
        with pytest.raises(ValueError, match="empty"):
            await wrapped("")

    asyncio.run(scenario())


def test_isolate_leaves_async_tools_unchanged_and_rejects_unknown_lane():
    async def browser_tool(url: str) -> str:
        return url

    assert isolate_mcp_tool(browser_tool) is browser_tool
    with pytest.raises(ValueError, match="未知执行通道"):
        isolate_mcp_tool(lambda: None, "nope")
